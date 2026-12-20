import argparse, os, tempfile
from html import escape
import json, re
from pathlib import Path
from .prepare_live import read_cases, sha256

DEMO_SOURCES = {
    "urgent2024-01": "urgent2024/fileid_394",
    "urgent2024-02": "urgent2024/fileid_645",
    "urgent2024-03": "urgent2024/fileid_669",
    "urgent2024-04": "urgent2024/fileid_280",
}


def _checked_target(root, relative):
    root_path = Path(root)
    if root_path.is_symlink(): raise ValueError("symlink rejected")
    root_resolved = root_path.resolve(); relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts or not relative_path.parts: raise ValueError("traversal rejected")
    current = root_resolved
    for component in relative_path.parts:
        current = current / component
        if current.is_symlink(): raise ValueError("symlink rejected")
    try: current.resolve(strict=False).relative_to(root_resolved)
    except ValueError as exc: raise ValueError("traversal rejected") from exc
    return current

def atomic(root, relative, content):
    target = _checked_target(root, relative); target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink(): raise ValueError("symlink rejected")
    temp_handle = tempfile.NamedTemporaryFile(mode="wb", dir=target.parent, delete=False)
    temp_path = Path(temp_handle.name)
    try:
        with temp_handle: temp_handle.write(content)
        os.chmod(temp_path, 0o644); os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True); raise

def _absolute_media(markdown_text):
    server_prefix = "http://10.8.161.5:18080/media/replica/"; return markdown_text.replace(server_prefix, "media/replica/").replace("media/replica/", server_prefix)

def archive(web_path, run_name, review_name, md_report, section, index_text):
    md_name = f"replica-{run_name}--{review_name}.md"
    html_name = f"replica-{run_name}--{review_name}.html"
    head_part, sep, _ = index_text.partition("</head>")
    if sep and "<head" in head_part:
        head = head_part[head_part.find("<head"):] + "</head>"
    else:
        head = "<head></head>"
    title = f"音频复原归档：{escape(run_name)} / {escape(review_name)}"
    head = re.sub(r"<title>.*?</title>", "", head, flags=re.S).replace("</head>", f"<title>{title}</title></head>")
    section = section.replace('href="REPLICA_REPORT.md"', f'href="{escape(md_name, quote=True)}"')
    page = f'<!doctype html><html lang="zh-CN">{head}<body><div class="wrap"><h1>{title}</h1><p><a href="index.html#replica">← 返回复原试听</a></p>{section}</div></body></html>'
    atomic(web_path, md_name, md_report.encode("utf-8"))
    atomic(web_path, html_name, page.encode("utf-8"))
    pattern = rf"replica-{re.escape(run_name)}--([A-Za-z0-9._-]+)\.html"
    links = []
    for path in sorted(web_path.iterdir(), key=lambda path: path.name, reverse=True):
        match = re.fullmatch(pattern, path.name)
        if match and path.name != html_name and not path.is_symlink() and path.is_file():
            links.append(f'<a href="{escape(path.name, quote=True)}">{escape(match.group(1))}</a>')
    return " · ".join(links)


def install(run, web, review_name, pairs):
    run_path = Path(run); web_path = Path(web); pair_list = list(pairs)
    html_body = "\n".join(html_part for html_part, md_part in pair_list)
    md_body = "\n\n".join(md_part for html_part, md_part in pair_list)
    suffix = "" if review_name == "review" else "-" + review_name
    notes_path = Path(__file__).resolve().parents[1] / "reports" / (run_path.name + suffix + ".md")
    notes = notes_path.read_text(encoding="utf-8").strip() if notes_path.is_file() else ""
    if notes:
        md_body = notes + "\n\n" + md_body
    title_text = f"音频复原 Agent：{run_path.name}（{review_name}）"
    md_report = f"# {title_text}\n\n{md_body}\n"
    index_text = _checked_target(web_path, "index.html").read_text(encoding="utf-8")
    start_marker = "<!-- REPLICA:START -->"; end_marker = "<!-- REPLICA:END -->"
    start_count = index_text.count(start_marker); end_count = index_text.count(end_marker)
    if start_count != end_count or start_count > 1: raise ValueError("malformed replica markers")
    section = f'''<section id="replica" class="replica">
<style>
#replica .comparison {{grid-template-columns:repeat(auto-fit,minmax(min(195px,100%),1fr))}}
#replica audio {{display:block;margin:10px 0 0}}
#replica summary {{cursor:pointer;color:#1d5c8a;padding:6px 0;font-weight:600}}
#replica .case {{overflow-wrap:anywhere}}
#replica td {{min-width:120px}}
#replica h2 {{overflow-wrap:anywhere}}
</style>
<h2>{escape(title_text)}</h2>
<p><a href="REPLICA_REPORT.md">完整编辑记录（Markdown）</a> · 绿色标记自动选中版，听检由你确认。下方转写来自 SURE。建议重点听对白交接、停顿、背景人声和混响尾音。</p>
{html_body}
</section>'''
    block = f"{start_marker}\n{section}\n{end_marker}"
    if start_count == 1:
        start_index = index_text.index(start_marker); end_index = index_text.index(end_marker)
        if end_index < start_index: raise ValueError("malformed replica markers")
        updated = index_text[:start_index] + block + index_text[end_index + len(end_marker):]
    else:
        footer_index = index_text.find("<footer")
        if footer_index == -1: raise ValueError("footer not found")
        updated = index_text[:footer_index] + block + "\n" + index_text[footer_index:]
    anchor = '<a href="#replica" style="color: white; font-weight: bold; font-size: 1.1em; margin-left: 16px;">试听复原结果与查看逐条报告 →</a>'
    if 'href="#replica"' not in updated:
        header_end = updated.find("</header>")
        if header_end == -1: raise ValueError("header not found")
        updated = updated[:header_end] + anchor + "\n" + updated[header_end:]
    links = archive(web_path, run_path.name, review_name, md_report, section, index_text)
    if links:
        navigation = f'<nav>同批次的其他试听记录：{links}</nav>'
        updated = updated.replace(section, section.replace("</h2>", "</h2>" + navigation, 1), 1)
    local_report = _absolute_media(md_report).encode("utf-8")
    atomic(run_path, Path(review_name) / "REPLICA_REPORT.md", local_report)
    if review_name == "review":
        atomic(run_path, "REPLICA_REPORT.md", local_report)
    atomic(web_path, "REPLICA_REPORT.md", md_report.encode("utf-8"))
    atomic(web_path, "index.html", updated.encode("utf-8"))

def target_metrics(result):
    fields = result["candidates"][0]["diff"]["fields"]
    return {name: detail["target"] for name, detail in fields.items()}


def describe_edit(candidate, parent, target):
    def effective(source):
        recipe = source["recipe"]
        return recipe["snr_db"] + recipe["snr_offset_db"]

    def deviation(source):
        measured = source["tags"].get("snr_db")
        if measured is None or target.get("snr_db") is None:
            return "—"
        return f"{abs(measured - target['snr_db']):.3f}"

    device = candidate["recipe"]["device"]
    setting = effective(candidate)
    if parent is None:
        return f"初版：{device}，Scaper 设置 {setting:.3f} dB；实测 SNR 与目标相差 {deviation(candidate)} dB。"
    change = setting - effective(parent)
    names = {"set_audio": "调设备或信噪比", "reselect_speaker": "重选音色", "voice_design": "设计音色",
             "add_speaker": "增加说话人", "remove_speaker": "移除说话人", "arrange_turns": "重排对白与停顿",
             "clear_edits": "清除旧编辑", "edit_audio": "Dots 编辑", "select_rir": "切换房间", "select_background": "更换背景"}
    operations = [names.get(item.get("type"), item.get("type", "")) for item in candidate.get("action_results", [])]
    details = "、".join(operations) or "调整混音"
    recipe = candidate["recipe"]
    turns = recipe.get("turns", [])
    if turns:
        parts = []
        for turn in turns:
            part = f"说话人 {turn.get('speaker', 0) + 1}：{len(turn.get('text', '').split())} 词，{turn.get('rate', 1):g} 倍速，停顿 {turn.get('pause_sec', 0):g} 秒"
            edit = turn.get("edit") or turn.get("edit_instruction")
            if edit:
                part += f"，Dots 编辑 {edit}"
            parts.append(part)
        details += "（" + " → ".join(parts) + "）"
    pause_gate = ((candidate.get("soft_gates") or {}).get("pause") or {})
    if pause_gate.get("evaluated"):
        if pause_gate.get("passed"):
            details += "，停顿软门禁通过"
        else:
            failures = ", ".join(pause_gate.get("failures") or []) or "未通过"
            details += f"，停顿软门禁未通过（{failures}）"
    stem = ((candidate.get("assets") or {}).get("chain") or {}).get("stem") or {}
    if isinstance(stem, dict) and stem.get("tail_sec") is not None:
        details += f"，干声 {stem['dry_duration_sec']:.2f} 秒，房间尾音 {stem['tail_sec']:.2f} 秒"
    ratio = candidate.get("duration_ratio")
    if ratio is not None:
        details += f"，成片时长为原音的 {ratio:.1%}"
    return (f"{candidate['id']}：{details}。设备 {parent['recipe']['device']} → {device}，"
            f"Scaper 设置 {setting:.3f} dB（{change:+.3f} dB）；"
            f"实测 SNR 与目标的差距 {deviation(parent)} → {deviation(candidate)} dB。")


def _public(value):
    if isinstance(value, dict):
        return {name: _public(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_public(item) for item in value]
    if isinstance(value, str):
        return re.sub(r"(?<![\w:/])/(?:[\w.\-]+/)+([\w.\-]+)", r"\1", value)
    return value


def _report_details(candidate):
    assets = candidate.get("assets") or {}
    asset_fields = (
        "voices", "rir", "background", "tts_calls", "voice_design_calls",
        "edit_calls", "chain", "inputs", "outputs", "dry_audio", "final",
    )
    return _public({
        "recipe": candidate.get("recipe"),
        "actions": candidate.get("actions") or [],
        "executed_operations": candidate.get("action_results") or [],
        "hard_gates": candidate.get("hard_gates") or {},
        "soft_gates": candidate.get("soft_gates") or {},
        "optimization": candidate.get("optimization") or {},
        "speaker_diagnostics": candidate.get("diagnostics") or {},
        "assets": {key: assets.get(key) for key in asset_fields if key in assets},
    })


def table(result):
    fields = [
        "snr_db", "rt60_sec", "c50_db", "duration_sec", "nonspeech_ratio",
        "leading_silence_sec", "trailing_silence_sec", "internal_silence_sec",
        "max_internal_pause_sec", "speaker_volume",
        "speaker_count", "multi_speaker", "gender", "profiles", "pitch", "overlap_ratio",
        "dnsmos_sig", "music_present", "speech_rate_wpm", "speech_rate_band",
        "external_noise_type", "noise_composition", "speech_music_events",
        "asr_transcript",
    ]
    candidates = result["candidates"]
    best_id = result.get("selected_id") or result.get("best_id") or result.get("preview_id")
    selected = next((candidate for candidate in candidates if candidate.get("id") == best_id), {})
    target = target_metrics(result)
    def raw(value):
        if value is None:
            return "—"
        return f"{value:.3f}" if isinstance(value, float) else str(value)
    def html_cell(value):
        return escape(raw(value))
    def md_cell(value):
        return escape(raw(value), quote=False).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", "<br>")
    header = ["SURE 指标", "原音目标", *[candidate.get("id", "") for candidate in candidates], "最终选中"]
    rows = [[field, target.get(field), *[(candidate.get("tags") or {}).get(field) for candidate in candidates], (selected.get("tags") or {}).get(field)] for field in fields]
    html = "<table><thead><tr>" + "".join(f"<th>{html_cell(value)}</th>" for value in header) + "</tr></thead><tbody>" + "\n".join("<tr>" + "".join(f"<td>{html_cell(value)}</td>" for value in row) + "</tr>" for row in rows) + "</tbody></table>"
    md = "| " + " | ".join(md_cell(value) for value in header) + " |\n| " + " | ".join("---" for value in header) + " |\n" + "\n".join("| " + " | ".join(md_cell(value) for value in row) + " |" for row in rows)
    return html, md


def render_case(case, row, result, trace, links):
    def dump(value):
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    qualified = bool(result.get("selected_qualified", result.get("best_id")))
    candidates = {candidate["id"]: candidate for candidate in result["candidates"]}
    def candidate_status(candidate):
        if candidate.get("valid"):
            return "硬门禁通过"
        failures = (candidate.get("hard_gates") or {}).get("failures") or []
        if "action_error" in failures:
            return "动作执行失败"
        if not candidate.get("wav"):
            return "无音频"
        return "硬门禁未通过"
    labels = {"original": "原音", "dry": "初版干声", "baseline": "初版混音", "selected": "自动选中" if qualified else "仅供试听"}
    for candidate in result["candidates"][1:]:
        name = candidate["id"]
        voices = candidate["recipe"].get("voices", [])
        source = "VoiceDesign" if any(isinstance(voice, dict) and voice.get("kind") == "voice_design" for voice in voices) else "外部音色"
        status = candidate_status(candidate)
        labels[name] = f"{name} · {source}混音 · {status}"
        labels[name + "_dry"] = f"{name} · {source}干声 · {status}"
    def link_label(name):
        return labels.get(name, "修订 " + name[4:] if name.startswith("rev_") else name)
    comparison_parts = []
    for name, url in links.items():
        style = "variant new" if name == "selected" and qualified else "variant"
        audio = f'<div class="{style}"><b>{escape(link_label(name))}</b><audio controls preload="none" src="{escape(url)}"></audio></div>'
        comparison_parts.append(audio)
    missing_audio = []
    for candidate in result["candidates"]:
        name = candidate.get("id")
        if not name or name in links or name in ("original", "dry", "selected"):
            continue
        status = candidate_status(candidate)
        issues = _public(", ".join(candidate.get("issues") or [])) or "无音频"
        missing_audio.append((name, status, issues))
        comparison_parts.append(
            f'<div class="variant"><b>{escape(name)} · {escape(status)}（无音频）</b>'
            f'<div class="meta">{escape(issues)}</div></div>'
        )
    comparison_html = '<div class="comparison">' + "".join(comparison_parts) + '</div>'
    audio_md_items = [f"[{escape(link_label(name))}]({url})" for name, url in links.items()]
    for name, status, issues in missing_audio:
        audio_md_items.append(
            f"**{escape(name + ' · ' + status + '（无音频）', quote=False)}**："
            + escape(issues, quote=False).replace("|", "\\|")
        )
    audio_md = " | ".join(audio_md_items)
    candidate_html_parts, candidate_md_parts = [], []
    target = target_metrics(result)
    for candidate in candidates.values():
        review = candidate.get("review") or {}
        accept = review.get("accept", "") if isinstance(review, dict) else ""
        status = "接受" if accept else "拒绝"
        if candidate.get("valid"):
            status += " · 硬门禁通过"
        elif candidate.get("wav"):
            status += " · 硬门禁未通过"
        parent = candidate["parent"] or "起点"
        issues = _public(", ".join(candidate["issues"])) or "通过"
        recipe = candidate["recipe"]
        voices = " + ".join(voice.get("id", "设计音色") for voice in recipe.get("voices", []) if isinstance(voice, dict))
        room = (recipe.get("rir") or {}).get("id", "直达声")
        background = (recipe.get("background") or {}).get("id", "关闭")
        summary = _public(f"{parent} → {candidate['id']} · {status} · 校验：{issues} · 音色：{voices} · RIR：{room} · 背景：{background}")
        details = json.dumps(_report_details(candidate), ensure_ascii=False, default=str, indent=2)
        description = describe_edit(candidate, candidates.get(candidate["parent"]), target)
        candidate_html_parts.append(f'<p>{escape(description)}<b>{status}</b></p>')
        candidate_html_parts.append(f'<p class="meta">{escape(summary)}</p>')
        candidate_html_parts.append(
            f'<details><summary>完整执行记录：{escape(candidate["id"])}</summary>'
            f'<pre>{escape(details)}</pre></details>'
        )
        candidate_md_parts.append(
            f"- {escape(description, quote=False)}\n  {escape(summary, quote=False)}\n\n"
            f"  ```json\n{details}\n  ```"
        )
    trace_html_parts, trace_md_parts = [], []
    for trace_item in trace:
        role, model, decision = trace_item.get("role", ""), trace_item.get("model", ""), trace_item.get("decision", "")
        step = _public(f"{role} · {model}：{dump(decision or trace_item.get('error', ''))}")
        trace_html_parts.append(f"<li>{escape(step)}</li>")
        trace_md_parts.append(f"1. {escape(step, quote=False)}")
    table_html, table_md = table(result)
    case_id, voice, seed = case.get("case_id", ""), row.get("voice", ""), row.get("seed", "")
    row_text, rir_path, bg_path = row.get("text", ""), Path(row["rir"]["path"]).name, Path(row["bg_asset"]["path"]).name
    selected_id = result.get("selected_id") or result.get("best_id") or result.get("preview_id", "")
    stop_reason = _public(result.get("stop_reason", ""))
    best_id = selected_id
    selected_label = "自动检查通过 · 待听检" if qualified else "未达硬门槛 · 试听候选"
    if not qualified and candidates.get(selected_id, {}).get("valid"):
        selected_label = "硬门槛通过 · 评审保留意见 · 试听候选"
    info = f"初版音色 {voice} · 种子 {seed} · 初版 RIR {rir_path} · 初版背景 {bg_path}"
    html_string = f'''<article class="case" id="replica-{escape(case_id)}">
      <h3>{escape(case_id)} · <span class="badge">{selected_label}：{escape(link_label(best_id))}</span></h3>
      <p class="meta">{escape(info)}</p><div class="text">合成文本：{escape(row_text)}</div>
      {comparison_html}{"".join(candidate_html_parts)}
      <details><summary>SURE 指标与转写对照</summary><div class="scroll">{table_html}</div></details>
      <details><summary>逐轮决策与停止原因</summary><ol>{"".join(trace_html_parts)}</ol>
      <p>停止原因：{escape(stop_reason)}</p></details></article>'''
    md_string = "\n\n".join([
        f"## {case_id} · {selected_label}：{link_label(best_id)}", escape(info, quote=False),
        f"合成文本：{escape(row_text, quote=False)}", audio_md,
        "### 实际配方与校验", "\n".join(candidate_md_parts),
        "### SURE 指标与转写", table_md, "### 逐轮决策（模型原始输出）",
        "\n".join(trace_md_parts), f"停止原因：{escape(stop_reason, quote=False)}",
    ])
    return html_string, md_string

def publish(run, web, review_name="review"):
    run_path = Path(run); review_root = run_path / review_name
    safe = r"[A-Za-z0-9][A-Za-z0-9._-]*"
    if not re.fullmatch(safe, review_name) or not re.fullmatch(safe, run_path.name): raise ValueError("unsafe review or run name")
    run_root = run_path.resolve()
    def inside_run(path): return path == run_root or run_root in path.parents
    cases = read_cases(run_path / "cases.json")
    if {case_id: case["source"]["sample_id"] for case_id, case in cases.items()} != DEMO_SOURCES:
        raise ValueError("Only the four demo sources can be published")
    generated = {}
    for line in (run_path / "fresh" / "generated.jsonl").read_text().splitlines():
        if line.strip():
            row = json.loads(line); case_id = row["case_id"]
            if not isinstance(case_id, str) or not re.fullmatch(safe, case_id) or case_id in generated: raise ValueError("unsafe or duplicate case id")
            generated[case_id] = row
    if set(generated) != set(cases): raise ValueError("case mapping mismatch")
    entries = []
    for case_id, case in cases.items():
        row = generated[case_id]
        if row.get("source", row.get("source_id")) != case["source"]["sample_id"]: raise ValueError("source mismatch")
        result = json.loads((review_root / case_id / "result.json").read_text()); trace = json.loads((review_root / case_id / "trace.json").read_text())
        candidates = result.get("candidates") if isinstance(result, dict) else None
        if not isinstance(candidates, list) or not candidates or not isinstance(trace, list): raise ValueError("invalid result or trace")
        candidate_paths = {}; candidate_valid = {}
        seen_candidate_ids = set()
        for position, candidate in enumerate(candidates):
            candidate_id = candidate.get("id") if isinstance(candidate, dict) else None
            if not isinstance(candidate_id, str) or not re.fullmatch(safe, candidate_id) or candidate_id.endswith("_dry") or candidate_id in seen_candidate_ids or candidate_id in {"original", "dry", "selected"}: raise ValueError("unsafe or duplicate candidate id")
            if (position == 0 and candidate_id != "baseline") or not isinstance(candidate.get("valid"), bool): raise ValueError("invalid candidate")
            seen_candidate_ids.add(candidate_id)
            raw_value = candidate.get("wav")
            if raw_value in ("", None) and not candidate.get("valid"):
                # A deterministic executor action can fail before producing audio; keep the
                # record in result.json but do not publish a nonexistent media file.
                candidate_valid[candidate_id] = False
                continue
            raw_wav = Path(raw_value); wav_path = raw_wav.resolve()
            if not raw_wav.is_absolute() or not inside_run(wav_path): raise ValueError("candidate wav must be absolute within run")
            dry = (candidate.get("assets") or {}).get("dry_audio")
            if position and isinstance(dry, dict) and dry.get("path"):
                dry_path = Path(dry["path"]).resolve()
                if not inside_run(dry_path) or sha256(dry_path) != dry.get("sha256"):
                    raise ValueError("invalid dry asset")
                if dry_path != Path(row["clean_audio"]).resolve():
                    candidate_paths[candidate_id + "_dry"] = dry_path
            candidate_paths[candidate_id] = wav_path; candidate_valid[candidate_id] = candidate["valid"]
        baseline_path = candidate_paths["baseline"]
        if baseline_path != Path(row["audio"]).resolve(): raise ValueError("baseline path mismatch")
        best_id = result.get("best_id")
        selected_id = result.get("selected_id") or best_id or result.get("preview_id")
        selected_qualified = bool(result.get("selected_qualified", bool(best_id)))
        if not isinstance(selected_id, str) or selected_id not in candidate_paths or selected_id not in seen_candidate_ids:
            raise ValueError("invalid selected candidate id")
        if selected_qualified and not candidate_valid.get(selected_id):
            raise ValueError("qualified candidate failed validation")
        if not selected_qualified and not next((candidate.get("preview_eligible") for candidate in result["candidates"] if candidate.get("id") == selected_id), False):
            raise ValueError("preview candidate is not eligible for listening")
        if "baseline" not in candidate_paths: raise ValueError("baseline candidate missing audio")
        best_path = (review_root / case_id / ("best.wav" if selected_qualified else "preview.wav")).resolve()
        if not inside_run(best_path): raise ValueError("best wav outside run")
        audio_paths = {
            "original": Path(case["source"]["audio"]).resolve(),
            "dry": Path(row["clean_audio"]).resolve(),
            "baseline": baseline_path,
            **{candidate_id: path for candidate_id, path in candidate_paths.items() if candidate_id != "baseline"},
            "selected": best_path,
        }
        audio_bytes = {}
        for audio_name, audio_path in audio_paths.items():
            if audio_name != "original" and not inside_run(audio_path):
                raise ValueError("generated WAV outside run")
            payload = audio_path.read_bytes()
            if not payload.startswith(b"RIFF"): raise ValueError("wav missing RIFF")
            audio_bytes[audio_name] = payload
        if sha256(baseline_path) != row["audio_sha256"]: raise ValueError("baseline sha mismatch")
        if audio_bytes["selected"] != audio_bytes[selected_id]: raise ValueError("selected wav hash mismatch")
        entries.append((case_id, case, row, result, trace, audio_bytes))
    rendered_inputs = []
    for case_id, case, row, result, trace, audio_bytes in entries:
        links = {}
        for audio_name, payload in audio_bytes.items():
            relative = f"media/replica/{run_path.name}/{review_name}/{case_id}/{audio_name}.wav"
            atomic(web, relative, payload); links[audio_name] = relative
        rendered_inputs.append((case, row, result, trace, links))
    pairs = [render_case(*item) for item in rendered_inputs]
    install(run, web, review_name, pairs)


def main():
    parser = argparse.ArgumentParser(); parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--web-dir", type=Path, default=Path(__file__).resolve().parents[2] / "tts-asr-data-agent/outputs/demo_similar_audio/web")
    parser.add_argument("--review-name", default="review"); args = parser.parse_args()
    publish(args.run.resolve(), args.web_dir.resolve(), args.review_name)

if __name__ == "__main__":
    main()
