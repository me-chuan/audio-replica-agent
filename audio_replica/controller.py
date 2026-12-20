import copy
import difflib
import json
import math
import re
import shutil
import wave
import audioop
from pathlib import Path

from . import gates
from .profile import normalize, compare

_W = re.compile(r"[a-z0-9']+")


def _words(s):
    return _W.findall(str(s or "").lower())


def _transcript(text, norm):
    t = _words(text)
    if not t:
        return True
    a = _words(norm.get("asr_transcript", "") if isinstance(norm, dict) else "")
    return bool(a) and difflib.SequenceMatcher(None, t, a, autojunk=False).ratio() >= 0.8


def _wav(path):
    iss = []
    m = {}
    try:
        with wave.open(str(path), "rb") as w:
            comp, sw, n, rate = (
                w.getcomptype(),
                w.getsampwidth(),
                w.getnframes(),
                w.getframerate(),
            )
            data = w.readframes(n)
            iss += ["not_pcm"] * (comp != "NONE") + ["bad_sample_width"] * (
                sw not in (1, 2, 3, 4)
            ) + ["empty"] * (n <= 0)
        maxv = (1 << (8 * sw - 1)) if sw in (1, 2, 3, 4) else 1
        d = audioop.bias(data, 1, -128) if sw == 1 and data else data
        okw = bool(d) and sw in (1, 2, 3, 4)
        peak = audioop.max(d, sw) if okw else 0
        rms = audioop.rms(d, sw) if okw else 0
        dur = n / rate if rate else 0
        aud = n > 0 and dur >= 0.05 and peak > maxv * 0.005 and rms > maxv * 0.001
        clip = peak >= maxv * 0.995 and rms >= maxv * 0.45
        m = {
            "pcm": comp == "NONE",
            "sample_width": sw,
            "frames": n,
            "rate": rate,
            "duration": dur,
            "peak": peak,
            "rms": rms,
            "audible": bool(aud),
            "clipping": bool(clip),
        }
        iss += ["inaudible"] * (not aud) + ["severe_clipping"] * clip
    except Exception as e:
        iss.append("wav_error:" + type(e).__name__)
        m = {"error": str(e)}
    return not iss, iss, m


def _cmp(t, norm, mode, raw):
    for x in (norm, raw):
        try:
            r = compare(t, x, mode)
            if r is not None:
                return r
        except Exception:
            pass
    return {}


def _dec(decide, role, ctx, default):
    try:
        r = decide(role, ctx)
        return r if isinstance(r, dict) else dict(default)
    except Exception as e:
        d = dict(default)
        d["reason"] = d.get("reason") or ("decide_error:" + type(e).__name__)
        return d


def _finite_positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _dry_path_from_assets(assets):
    if not isinstance(assets, dict):
        return None
    value = assets.get("dry_audio")
    if isinstance(value, dict):
        value = value.get("path")
    if isinstance(value, str) and value:
        return value
    inputs = assets.get("inputs")
    if isinstance(inputs, list):
        for item in inputs:
            if isinstance(item, dict) and item.get("role") in ("dry_audio", "clean_audio"):
                path = item.get("path")
                if isinstance(path, str) and path:
                    return path
    return None


def run(
    request,
    output_dir,
    decide,
    render,
    tag,
    *,
    max_revisions=5,
    max_probes=2,
    apply_action=None,
):
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    text = request.get("text", "")
    mode = request.get("mode")
    target = request.get("target_tags", {})
    try:
        target_norm = normalize(target)
    except Exception:
        target_norm = target if isinstance(target, dict) else {}
    if not isinstance(target_norm, dict):
        target_norm = {}
    original_duration = request.get("original_duration_sec")
    if original_duration is None:
        original_duration = target_norm.get("duration_sec")
    max_consecutive_rejects = request.get("max_consecutive_rejects")
    if max_consecutive_rejects is not None and (
        isinstance(max_consecutive_rejects, bool)
        or not isinstance(max_consecutive_rejects, int)
        or max_consecutive_rejects < 1
    ):
        max_consecutive_rejects = None

    cands = []
    probes = []
    by_id = {}
    best_id = None
    best_wav = None
    preview_id = None
    preview_wav = None
    preview_rank = None
    active_id = None
    rejects = 0
    rev = 0
    stop_reason = "max_revisions"

    def cbase(
        cid,
        recipe,
        wav,
        norm,
        comp,
        parent,
        actions,
        meas,
        issues,
        ok,
        review=None,
        *,
        hard_gates=None,
        optimization=None,
        diagnostics=None,
        assets=None,
        action_results=None,
        soft_gates=None,
    ):
        return {
            "id": cid,
            "recipe": recipe,
            "wav": wav,
            "tags": norm,
            "diff": comp,
            "review": review or {},
            "parent": parent,
            "actions": actions,
            "action_results": action_results or [],
            "measurements": meas,
            "issues": issues,
            "valid": ok,
            "hard_gates": hard_gates or {"evaluated": False, "passed": False},
            "soft_gates": soft_gates
            or {
                "pause": {
                    "evaluated": False,
                    "soft": True,
                    "hard_gate": False,
                    "passed": None,
                    "failures": [],
                }
            },
            "optimization": optimization,
            "diagnostics": diagnostics or {},
            "assets": assets or {},
            "text": text,
            "mode": mode,
            "target_tags": target,
            "request": request,
            "history": cands,
            "probes": probes,
            "best_id": best_id,
            "active_id": active_id,
            "capabilities": request.get("decision_context"),
        }

    def context(c, **kw):
        d = cbase(
            c["id"],
            c["recipe"],
            c["wav"],
            c["tags"],
            c["diff"],
            c["parent"],
            c["actions"],
            c.get("measure", {}),
            c.get("issues", []),
            c.get("valid", False),
            c["review"],
            hard_gates=c.get("hard_gates"),
            optimization=c.get("optimization"),
            diagnostics=c.get("diagnostics"),
            assets=c.get("assets"),
            action_results=c.get("action_results"),
            soft_gates=c.get("soft_gates"),
        )
        d["best_id"] = best_id
        d["active_id"] = active_id
        if "diagnosis" in kw:
            d["diagnosis"] = kw["diagnosis"]
        if "capabilities" not in d:
            d["capabilities"] = request.get("decision_context")
        return d

    def evaluate(cid, recipe, parent, actions, cdir, action_record=None):
        cdir.mkdir(parents=True, exist_ok=True)
        issues = []
        raw = {}
        norm = {}
        comp = {}
        meas = {}
        wav = ""
        ok = False
        wav_ok = False
        transcript_ok = True
        precheck = None
        render_assets = {}
        action_results = []
        if isinstance(action_record, dict):
            action_results = action_record.get("operations", [])
        try:
            rendered = render(copy.deepcopy(recipe), str(cdir))
            if isinstance(rendered, dict):
                wav = str(rendered.get("wav") or rendered.get("path") or "")
                if isinstance(rendered.get("assets"), dict):
                    render_assets = rendered["assets"]
                elif "assets" not in rendered:
                    render_assets = {
                        key: value for key, value in rendered.items() if key not in ("wav",)
                    }
                if rendered.get("action_results") is not None and not action_results:
                    action_results = rendered.get("action_results") or []
                if isinstance(rendered.get("precheck"), dict):
                    precheck = rendered["precheck"]
            elif rendered is not None:
                wav = str(rendered)
            if precheck is not None and not precheck.get("passed", True):
                raw = precheck.get("tags") if isinstance(precheck.get("tags"), dict) else {}
                norm = raw if isinstance(raw, dict) else {}
                comp = {}
                wav_ok = False
                meas = {}
                ok = False
                transcript_ok = True
                failures = precheck.get("failures") or ["failed"]
                issues.extend("dry_precheck:" + str(failure) for failure in failures)
            else:
                precheck = None
                raw = tag(wav)
                try:
                    norm = normalize(raw)
                except Exception as e:
                    issues.append("normalize_error:" + type(e).__name__)
                    norm = raw if isinstance(raw, dict) else {}
                if not isinstance(norm, dict):
                    norm = {}
                comp = _cmp(target, norm, mode, raw)
                wav_ok, wi, wm = _wav(wav)
                issues += wi
                meas = wm
                ok = wav_ok
                transcript_ok = True
                if ok and not _transcript(text, norm):
                    ok = False
                    transcript_ok = False
                    issues.append("transcript_mismatch")
        except Exception as e:
            ok = False
            transcript_ok = False
            issues.append("eval_error:" + type(e).__name__ + ":" + str(e)[:120])

        # Duration optimization score is always computed when possible.
        original = _finite_positive(original_duration)
        candidate_duration = _finite_positive(meas.get("duration"))
        ratio = None
        score = None
        if original is not None and candidate_duration is not None:
            ratio = candidate_duration / original
            score = gates.duration_ratio_score(ratio)
        optimization = {
            "duration_ratio": ratio,
            "duration_ratio_score": score,
            "target_duration_ratio": gates.TARGET_DURATION_RATIO,
            "within_five_percent": ratio is not None and 0.95 <= ratio <= 1.05,
            "score": score,
            "direction": "closer_to_1",
        }

        hard_gates = {
            "evaluated": False,
            "passed": False,
            "failures": [],
            "basic_audio": {"passed": bool(wav_ok)},
            "transcript": {"passed": bool(transcript_ok)},
        }
        if precheck is not None and not precheck.get("passed", True):
            hard_gates = {
                "evaluated": False,
                "passed": False,
                "failures": ["dry_precheck"],
                "basic_audio": {"passed": False},
                "transcript": {"passed": False},
                "dry_precheck": {
                    key: value
                    for key, value in precheck.items()
                    if key != "tags"
                },
            }
        elif wav_ok:
            gate_result = gates.evaluate_hard_gates(
                target_norm,
                norm,
                original_duration_sec=original_duration,
                candidate_duration_sec=meas.get("duration"),
            )
            hard_gates = {
                **gate_result,
                "basic_audio": {"passed": True},
                "transcript": {"passed": transcript_ok},
            }
            if not gate_result["passed"]:
                ok = False
                for failure in gate_result["failures"]:
                    issue = "hard_gate:" + failure
                    if issue not in issues:
                        issues.append(issue)
            if not transcript_ok:
                hard_gates["passed"] = False
                hard_gates["failures"].append("transcript")
        else:
            failures = []
            if not wav_ok:
                failures.append("basic_audio")
            if not transcript_ok:
                failures.append("transcript")
            hard_gates = {
                "evaluated": False,
                "passed": False,
                "failures": failures or ["evaluation_error"],
                "basic_audio": {"passed": bool(wav_ok)},
                "transcript": {"passed": bool(transcript_ok)},
            }
        optimization["hard_gate_passed"] = bool(ok)

        soft_gates = {
            "pause": {
                "evaluated": False,
                "soft": True,
                "hard_gate": False,
                "passed": None,
                "failures": [],
            }
        }
        if precheck is None and isinstance(norm, dict) and norm:
            soft_gates = {
                "pause": gates.evaluate_pause_gate(target_norm, norm),
            }

        diagnostics = {}
        if precheck is not None and not precheck.get("passed", True):
            diagnostics["dry_precheck"] = {
                key: value for key, value in precheck.items() if key != "tags"
            }
            diagnostics["speaker_source"] = {
                "source": "tts",
                "reason": "dry_precheck_failed",
                "target": precheck.get("target"),
                "dry": precheck.get("dry"),
                "mix": None,
            }
        dry_groups = request.get("dry_tag_groups")
        dry_path = _dry_path_from_assets(render_assets)
        stem = (render_assets.get("chain") or {}).get("stem") or {}
        if isinstance(stem, dict) and isinstance(stem.get("tail_sec"), (float, int)):
            diagnostics["rir_tail_sec"] = stem["tail_sec"]
            diagnostics["dry_duration_sec"] = stem.get("dry_duration_sec")
            if original:
                diagnostics["target_dry_duration_sec"] = max(0, original - stem["tail_sec"])
        if dry_groups and dry_path and wav_ok:
            try:
                dry_raw = tag(dry_path, groups=dry_groups)
                try:
                    dry_norm = normalize(dry_raw)
                except Exception:
                    dry_norm = dry_raw if isinstance(dry_raw, dict) else {}
                if not isinstance(dry_norm, dict):
                    dry_norm = {}
                diagnostics["speaker_source"] = gates.diagnose_speaker_source(
                    target_norm, dry_norm, norm
                )
                diagnostics["dry_speaker"] = gates.speaker_requirement(dry_norm)
                diagnostics["mix_speaker"] = gates.speaker_requirement(norm)
            except Exception as e:
                diagnostics["dry_tag_error"] = type(e).__name__ + ":" + str(e)[:120]

        candidate_for_review = cbase(
            cid,
            recipe,
            wav,
            norm,
            comp,
            parent,
            actions,
            meas,
            issues,
            ok,
            hard_gates=hard_gates,
            optimization=optimization,
            diagnostics=diagnostics,
            assets=render_assets,
            action_results=action_results,
            soft_gates=soft_gates,
        )
        candidate_for_review["preview_eligible"] = bool(wav_ok)
        dec = _dec(
            decide,
            "revision",
            candidate_for_review,
            {"accept": False, "stop": False, "reason": ""},
        )
        accept = bool(dec.get("accept")) and ok
        reason = str(dec.get("reason", "") or "")
        if not ok:
            msg = ";".join(issues)
            reason = (reason + " | " + msg) if reason else msg
        review = {"accept": accept, "stop": bool(dec.get("stop")), "reason": reason}
        return {
            "id": cid,
            "recipe": recipe,
            "wav": wav,
            "tags": norm,
            "diff": comp,
            "review": review,
            "parent": parent,
            "actions": actions,
            "action_results": action_results,
            "issues": issues,
            "valid": ok,
            "measure": meas,
            "hard_gates": hard_gates,
            "soft_gates": soft_gates,
            "optimization": optimization,
            "duration_ratio": ratio,
            "duration_ratio_score": score,
            "preview_eligible": bool(wav_ok),
            "diagnostics": diagnostics,
            "assets": render_assets,
        }

    def getc(bid):
        if bid and bid in by_id:
            return by_id[bid]
        if bid == "best" and best_id:
            return by_id.get(best_id)
        return by_id.get(active_id) or (cands[-1] if cands else None)

    def apply(c):
        nonlocal best_id, best_wav, active_id, rejects, preview_id, preview_wav, preview_rank
        cands.append(c)
        by_id[c["id"]] = c
        if c.get("preview_eligible"):
            failures = (c.get("hard_gates") or {}).get("failures") or []
            ratio = (c.get("optimization") or {}).get("duration_ratio")
            duration_error = abs(float(ratio) - 1.0) if isinstance(ratio, (int, float)) else float("inf")
            rank = ("transcript" in failures, len(failures), duration_error, -len(cands))
            if preview_rank is None or rank < preview_rank:
                preview_id = c["id"]
                preview_wav = c["wav"]
                preview_rank = rank
        if c["review"]["accept"] and c.get("valid"):
            best_id = c["id"]
            best_wav = c["wav"]
            active_id = c["id"]
            rejects = 0
        else:
            rejects += 1

    def failed_action_candidate(cid, base, plan, error):
        message = "action_error:" + type(error).__name__ + ":" + str(error)[:240]
        hard_gates = {
            "evaluated": False,
            "passed": False,
            "failures": ["action_error"],
            "basic_audio": {"passed": False},
            "transcript": {"passed": False},
        }
        optimization = {
            "duration_ratio": None,
            "duration_ratio_score": None,
            "target_duration_ratio": gates.TARGET_DURATION_RATIO,
            "score": None,
            "direction": "closer_to_1",
            "hard_gate_passed": False,
        }
        return {
            "id": cid,
            "recipe": copy.deepcopy(base["recipe"]),
            "wav": "",
            "tags": {},
            "diff": {},
            "review": {"accept": False, "stop": False, "reason": message},
            "parent": base["id"],
            "actions": [plan],
            "action_results": [],
            "issues": [message],
            "valid": False,
            "measure": {},
            "hard_gates": hard_gates,
            "soft_gates": {
                "pause": {
                    "evaluated": False,
                    "soft": True,
                    "hard_gate": False,
                    "passed": None,
                    "failures": [],
                }
            },
            "optimization": optimization,
            "duration_ratio": None,
            "duration_ratio_score": None,
            "diagnostics": {},
            "assets": {},
        }

    r0 = copy.deepcopy(request.get("recipe", {}))
    base = evaluate(
        "baseline",
        r0 if isinstance(r0, dict) else {},
        None,
        [],
        out / "candidates" / "baseline",
    )
    apply(base)
    trials = request.get("voice_trials") or []
    if len(trials) > max_revisions:
        raise ValueError("voice trials exceed revision budget")
    if base["review"]["stop"] and not trials:
        stop_reason = base["review"]["reason"] or "review_stop"
    elif max_consecutive_rejects is not None and rejects >= max_consecutive_rejects:
        stop_reason = (
            "rejected_twice" if max_consecutive_rejects == 2 else f"rejected_{max_consecutive_rejects}_times"
        )
    else:
        while rev < max_revisions:
            cur = cands[-1]
            if rev < len(trials):
                plan = trials[rev]
                diagnosis = ""
            else:
                dr = _dec(decide, "reasoner", context(cur), {"diagnosis": ""})
                diagnosis = dr.get("diagnosis", "") if isinstance(dr, dict) else ""
                plan = _dec(
                    decide,
                    "planner",
                    context(cur, diagnosis=diagnosis),
                    {"action": "stop"},
                )
            action = plan.get("action", "stop")
            if action == "stop":
                stop_reason = plan.get("reason") or diagnosis or "planner_stop"
                break
            if action == "probe":
                if len(probes) >= max_probes:
                    stop_reason = "max_probes"
                    break
                b = getc(plan.get("base_id")) or cur
                groups = plan.get("groups")
                try:
                    praw = tag(b["wav"], groups=groups)
                    try:
                        pnorm = normalize(praw)
                    except Exception:
                        pnorm = praw if isinstance(praw, dict) else {}
                except Exception as e:
                    praw = {"error": type(e).__name__}
                    pnorm = {}
                probes.append(
                    {
                        "base_id": b["id"],
                        "groups": groups,
                        "tags": praw,
                        "normalized": pnorm,
                    }
                )
                continue
            if action != "edit":
                stop_reason = "unknown_action:" + str(action)
                break
            b = getc(plan.get("base_id")) or cur
            changes = plan.get("changes") or {}
            changes = changes if isinstance(changes, dict) else {}
            rev += 1
            cid = "rev_%d" % rev
            candidate_dir = out / "candidates" / cid
            action_record = None
            if apply_action is not None:
                try:
                    outcome = apply_action(copy.deepcopy(b["recipe"]), plan, cid)
                    if isinstance(outcome, tuple) and len(outcome) == 2:
                        rec, action_record = outcome
                    elif isinstance(outcome, dict) and "recipe" in outcome:
                        rec = outcome["recipe"]
                        action_record = outcome
                    elif isinstance(outcome, dict):
                        rec = outcome
                    else:
                        raise ValueError("action executor returned an invalid result")
                    c = evaluate(
                        cid,
                        rec,
                        b["id"],
                        [plan],
                        candidate_dir,
                        action_record=action_record,
                    )
                except Exception as e:
                    c = failed_action_candidate(cid, b, plan, e)
                    cdir = candidate_dir
                    cdir.mkdir(parents=True, exist_ok=True)
            else:
                rec = copy.deepcopy(b["recipe"])
                rec = rec if isinstance(rec, dict) else {}
                rec.update(copy.deepcopy(changes))
                c = evaluate(cid, rec, b["id"], [plan], candidate_dir)
            apply(c)
            if rev < len(trials):
                continue
            if c["review"]["stop"]:
                stop_reason = c["review"]["reason"] or "review_stop"
                break
            if max_consecutive_rejects is not None and rejects >= max_consecutive_rejects:
                stop_reason = (
                    "rejected_twice"
                    if max_consecutive_rejects == 2
                    else f"rejected_{max_consecutive_rejects}_times"
                )
                break
        else:
            stop_reason = "max_revisions"
    bp = out / "best.wav"
    if best_id and best_wav:
        try:
            shutil.copyfile(best_wav, bp)
        except Exception:
            pass
    elif bp.exists():
        bp.unlink()
    preview_path = out / "preview.wav"
    if best_id is None and preview_id and preview_wav:
        try:
            shutil.copyfile(preview_wav, preview_path)
        except Exception:
            pass
    elif preview_path.exists():
        preview_path.unlink()
    res = {
        "best_id": best_id,
        "preview_id": preview_id if best_id is None else None,
        "selected_id": best_id or preview_id,
        "selected_qualified": bool(best_id),
        "stop_reason": stop_reason,
        "candidates": cands,
    }
    (out / "result.json").write_text(
        json.dumps(res, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return res
