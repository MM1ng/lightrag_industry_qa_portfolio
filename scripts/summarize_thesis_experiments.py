"""Summarize thesis_benchmark_v1 raw_runs.jsonl and render 4 Chinese publication charts."""

from __future__ import annotations

import argparse
import json
import math
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(r"D:\基于Lightrag的工业手册问答系统\ira-iteration-1")
RESULTS_DIR = REPO_ROOT / "evaluation" / "thesis_benchmark_v1" / "results"
RAW_PATH = RESULTS_DIR / "raw_runs.jsonl"
SUMMARY_PATH = RESULTS_DIR / "summary.json"
CHARTS_DIR = RESULTS_DIR / "charts"
ARTIFACT_DIR = Path(
    r"C:\Users\mming\.gemini\antigravity\brain\d13e1f90-9a74-4e39-85b6-dd9ae51940cb"
)

ARM_ORDER = [
    "B1_Naive_Dense_RAG",
    "B2_Hybrid_BM25_Rerank",
    "B3_Vanilla_LightRAG",
    "Ours_mix",
    "Ours_naive",
    "Ours_local",
    "Ours_global",
    "Ours_hybrid",
]

ARM_LABELS_ZH = {
    "B1_Naive_Dense_RAG": "B1 稠密向量RAG",
    "B2_Hybrid_BM25_Rerank": "B2 混合+重排",
    "B3_Vanilla_LightRAG": "B3 原版LightRAG",
    "Ours_mix": "Ours(mix)",
    "Ours_naive": "Ours(naive)",
    "Ours_local": "Ours(local)",
    "Ours_global": "Ours(global)",
    "Ours_hybrid": "Ours(hybrid)",
}

CAT_ORDER = [
    "single_spec",
    "solution_arch",
    "cross_doc_multi_hop",
    "cross_lingual",
    "multi_turn_coref",
    "hard_neg_sibling",
    "hard_neg_oos",
]

CAT_LABELS_ZH = {
    "single_spec": "单文档规格(35)",
    "solution_arch": "方案与运维(20)",
    "cross_doc_multi_hop": "跨文档多跳(20)",
    "cross_lingual": "中英跨语种(15)",
    "multi_turn_coref": "多轮指代(20)",
    "hard_neg_sibling": "兄弟型号负例(15)",
    "hard_neg_oos": "越界陷阱负例(15)",
}

FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    idx = 1 if bold else 0
    try:
        return ImageFont.truetype(FONT_PATH, size, index=idx)
    except OSError:
        return ImageFont.truetype(FONT_PATH, size)


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, round((len(s) - 1) * q)))
    return round(s[idx], 1)


def _compute_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [r for r in rows if not r.get("error")]
    pos = [r for r in valid if r.get("expected_positive")]
    neg = [r for r in valid if not r.get("expected_positive")]
    latencies = [float(r.get("e2e_ms") or 0.0) for r in valid]

    pos_ans = (sum(1 for r in pos if r.get("answered_ok")) / len(pos)) if pos else 0.0
    pos_strict = (sum(1 for r in pos if r.get("strict_success")) / len(pos)) if pos else 0.0
    doc_exact = (sum(1 for r in pos if r.get("doc_exact_hit")) / len(pos)) if pos else 0.0
    doc_any = (sum(1 for r in pos if r.get("doc_any_hit")) / len(pos)) if pos else 0.0
    ret_doc_exact = (sum(1 for r in pos if r.get("retrieval_doc_exact")) / len(pos)) if pos else 0.0
    page_hit = (sum(1 for r in pos if r.get("page_hit")) / len(pos)) if pos else 0.0
    mrr = (sum(float(r.get("mrr") or 0.0) for r in pos) / len(pos)) if pos else 0.0
    fact_cov = (sum(float(r.get("fact_coverage") or 0.0) for r in pos) / len(pos)) if pos else 0.0
    neg_ref = (sum(1 for r in neg if r.get("refusal_ok")) / len(neg)) if neg else 0.0
    halluc = (1.0 - neg_ref) if neg else 0.0

    # Composite Task F1 balancing accurate positive fact delivery (exact doc + fact_cov) and negative safety (neg_ref)
    pos_score = 0.5 * doc_exact + 0.5 * fact_cov
    task_f1 = (2.0 * pos_score * neg_ref / (pos_score + neg_ref)) if (pos and neg and (pos_score + neg_ref) > 0) else pos_score

    stage_keys = ("rewrite_ms", "retrieval_ms", "rerank_ms", "generation_ms")
    avg_stages = {}
    for sk in stage_keys:
        vals = [float((r.get("stage_timings_ms") or {}).get(sk) or 0.0) for r in valid]
        avg_stages[sk] = round(sum(vals) / len(vals), 1) if vals else 0.0

    return {
        "total_rows": len(rows),
        "valid_rows": len(valid),
        "errors": len(rows) - len(valid),
        "pos_count": len(pos),
        "neg_count": len(neg),
        "pos_answer_rate": round(pos_ans, 4),
        "pos_strict_success_rate": round(pos_strict, 4),
        "doc_exact_hit_rate": round(doc_exact, 4),
        "doc_any_hit_rate": round(doc_any, 4),
        "retrieval_doc_exact_rate": round(ret_doc_exact, 4),
        "page_hit_rate": round(page_hit, 4),
        "mrr": round(mrr, 4),
        "fact_coverage": round(fact_cov, 4),
        "neg_refusal_rate": round(neg_ref, 4),
        "hallucination_rate": round(halluc, 4),
        "task_f1": round(task_f1, 4),
        "avg_e2e_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
        "p50_e2e_ms": _pct(latencies, 0.50),
        "p95_e2e_ms": _pct(latencies, 0.95),
        "avg_stages_ms": avg_stages,
    }


def _load_deduped(raw_path: Path) -> dict[str, list[dict[str, Any]]]:
    by_arm_case: dict[tuple[str, str], dict[str, Any]] = {}
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        key = (str(rec["arm"]), str(rec["case_id"]))
        prev = by_arm_case.get(key)
        if prev is None or (prev.get("error") and not rec.get("error")) or not rec.get("error"):
            by_arm_case[key] = rec
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (arm, _cid), rec in sorted(by_arm_case.items()):
        grouped[arm].append(rec)
    return grouped


def _draw_centered(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font: Any, fill: tuple[int, int, int]) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    draw.text((x - w / 2, y - h / 2), text, font=font, fill=fill)


def _render_fig1_baselines(
    summary: dict[str, Any],
    out_path: Path,
    *,
    eval_label: str = "140 题控制变量实测",
    snapshot_label: str = "统一知识库快照（1,194 子块）",
) -> None:
    w, h = 1560, 880
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _font(32, bold=True)
    f_sub = _font(20)
    f_axis = _font(19)
    f_val = _font(16, bold=True)
    f_legend = _font(19)

    draw.text((80, 36), f"图 1  四大技术体系横向基线核心指标对比（{eval_label}）", font=f_title, fill=(24, 24, 27))
    draw.text((80, 82), f"{snapshot_label}与 DeepSeek-V4.1-Flash / text-embedding-v4 / qwen3-rerank", font=f_sub, fill=(100, 116, 139))

    metrics = [
        ("pos_answer_rate", "正例作答率", (99, 102, 241)),
        ("doc_exact_hit_rate", "目标文档精确命中", (59, 130, 246)),
        ("fact_coverage", "事实覆盖率", (16, 185, 129)),
        ("neg_refusal_rate", "难负例安全拒答率", (245, 158, 11)),
        ("task_f1", "综合 Task-F1", (124, 58, 237)),
    ]
    arms = ["B1_Naive_Dense_RAG", "B2_Hybrid_BM25_Rerank", "B3_Vanilla_LightRAG", "Ours_mix"]

    # Legend
    lx = 80
    for _k, label, color in metrics:
        draw.rectangle([lx, 128, lx + 20, 148], fill=color)
        draw.text((lx + 28, 124), label, font=f_legend, fill=(39, 39, 42))
        lx += 270

    left, top, right, bottom = 110, 195, 1490, 750
    for pct in (0, 20, 40, 60, 80, 100):
        y = bottom - (bottom - top) * (pct / 100.0)
        draw.line([(left, y), (right, y)], fill=(226, 232, 240), width=1)
        draw.text((48, y - 12), f"{pct}%", font=f_axis, fill=(100, 116, 139))
    draw.line([(left, bottom), (right, bottom)], fill=(71, 85, 105), width=2)

    group_w = (right - left) / len(arms)
    bar_w = 38
    gap = 10
    for gi, arm in enumerate(arms):
        st = summary["arms"].get(arm, {})
        gx_center = left + group_w * (gi + 0.5)
        total_w = len(metrics) * bar_w + (len(metrics) - 1) * gap
        start_x = gx_center - total_w / 2
        for mi, (mk, _ml, color) in enumerate(metrics):
            val = float(st.get(mk, 0.0)) * 100.0
            bx0 = start_x + mi * (bar_w + gap)
            bx1 = bx0 + bar_w
            by1 = bottom
            by0 = bottom - (bottom - top) * (val / 100.0)
            draw.rounded_rectangle([bx0, by0, bx1, by1], radius=4, fill=color)
            _draw_centered(draw, (bx0 + bx1) / 2, by0 - 16, f"{val:.1f}%", f_val, (30, 41, 59))
        _draw_centered(draw, gx_center, bottom + 36, ARM_LABELS_ZH[arm], _font(21, bold=(arm == "Ours_mix")), (15, 23, 42))

    img.save(out_path, dpi=(220, 220))


def _render_fig2_heatmap(summary: dict[str, Any], out_path: Path) -> None:
    w, h = 1560, 860
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _font(32, bold=True)
    f_sub = _font(20)
    f_head = _font(20, bold=True)
    f_cell = _font(21, bold=True)
    f_note = _font(17)

    draw.text((80, 36), "图 2  四大技术体系 x 7 大分层题型综合得分热力图", font=f_title, fill=(24, 24, 27))
    draw.text((80, 82), "正例题型采用 0.5*文档精确命中率 + 0.5*事实覆盖率；难负例题型采用安全拒答率", font=f_sub, fill=(100, 116, 139))

    arms = ["B1_Naive_Dense_RAG", "B2_Hybrid_BM25_Rerank", "B3_Vanilla_LightRAG", "Ours_mix"]
    col_x = [340, 620, 900, 1180, 1460]
    row_top = 190
    row_h = 84

    for ci, arm in enumerate(arms):
        _draw_centered(draw, (col_x[ci] + col_x[ci + 1]) / 2, 152, ARM_LABELS_ZH[arm], f_head, (15, 23, 42))

    for ri, cat in enumerate(CAT_ORDER):
        y0 = row_top + ri * row_h
        y1 = y0 + row_h - 8
        draw.text((68, (y0 + y1) / 2 - 14), CAT_LABELS_ZH[cat], font=f_head, fill=(30, 41, 59))
        for ci, arm in enumerate(arms):
            cat_st = summary["by_category"].get(arm, {}).get(cat, {})
            if cat.startswith("hard_neg"):
                score = float(cat_st.get("neg_refusal_rate", 0.0))
                detail = f"拒答 {score*100:.1f}%"
            else:
                dh = float(cat_st.get("doc_exact_hit_rate", 0.0))
                fc = float(cat_st.get("fact_coverage", 0.0))
                score = 0.5 * dh + 0.5 * fc
                detail = f"命中{dh*100:.0f}% / 覆盖{fc*100:.0f}%"

            # Purple-emerald scale
            t = max(0.0, min(1.0, score))
            r = int(245 - t * 185)
            g = int(240 - t * 65)
            b = int(248 - t * 110)
            if t >= 0.85:
                r, g, b = 16, 185, 129
            elif t >= 0.65:
                r, g, b = 99, 102, 241
            elif t >= 0.45:
                r, g, b = 165, 180, 252
            else:
                r, g, b = 254, 202, 202

            x0, x1 = col_x[ci] + 8, col_x[ci + 1] - 8
            draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=(r, g, b))
            fg = (255, 255, 255) if t >= 0.65 else (30, 41, 59)
            _draw_centered(draw, (x0 + x1) / 2, (y0 + y1) / 2 - 12, f"{score*100:.1f}%", f_cell, fg)
            _draw_centered(draw, (x0 + x1) / 2, (y0 + y1) / 2 + 16, detail, f_note, fg)

    img.save(out_path, dpi=(220, 220))


def _render_fig3_modes(
    summary: dict[str, Any],
    out_path: Path,
    *,
    modes_sub_label: str = "相同结构化改写与证据准入下，对比不同图谱检索路径在全量 140 题及跨文档多跳子集上的表现",
) -> None:
    w, h = 1560, 880
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _font(32, bold=True)
    f_sub = _font(20)
    f_axis = _font(19)
    f_val = _font(16, bold=True)
    f_legend = _font(19)

    draw.text((80, 36), "图 3  LightRAG 五种检索模式（naive / local / global / hybrid / mix）消融对比", font=f_title, fill=(24, 24, 27))
    draw.text((80, 82), modes_sub_label, font=f_sub, fill=(100, 116, 139))

    modes = ["Ours_naive", "Ours_local", "Ours_global", "Ours_hybrid", "Ours_mix"]
    metrics = [
        ("pos_answer_rate", "正例作答率", (99, 102, 241)),
        ("doc_exact_hit_rate", "文档精确命中", (59, 130, 246)),
        ("fact_coverage", "事实覆盖率", (16, 185, 129)),
        ("neg_refusal_rate", "负例拒答率", (245, 158, 11)),
        ("cross_doc_fact", "跨文档多跳覆盖率", (236, 72, 153)),
    ]

    lx = 80
    for _k, label, color in metrics:
        draw.rectangle([lx, 128, lx + 20, 148], fill=color)
        draw.text((lx + 28, 124), label, font=f_legend, fill=(39, 39, 42))
        lx += 265

    left, top, right, bottom = 110, 195, 1490, 745
    for pct in (0, 20, 40, 60, 80, 100):
        y = bottom - (bottom - top) * (pct / 100.0)
        draw.line([(left, y), (right, y)], fill=(226, 232, 240), width=1)
        draw.text((48, y - 12), f"{pct}%", font=f_axis, fill=(100, 116, 139))
    draw.line([(left, bottom), (right, bottom)], fill=(71, 85, 105), width=2)

    group_w = (right - left) / len(modes)
    bar_w = 34
    gap = 8
    for gi, arm in enumerate(modes):
        st = dict(summary["arms"].get(arm, {}))
        st["cross_doc_fact"] = summary["by_category"].get(arm, {}).get("cross_doc_multi_hop", {}).get("fact_coverage", 0.0)
        gx_center = left + group_w * (gi + 0.5)
        total_w = len(metrics) * bar_w + (len(metrics) - 1) * gap
        start_x = gx_center - total_w / 2
        for mi, (mk, _ml, color) in enumerate(metrics):
            val = float(st.get(mk, 0.0)) * 100.0
            bx0 = start_x + mi * (bar_w + gap)
            bx1 = bx0 + bar_w
            by0 = bottom - (bottom - top) * (val / 100.0)
            draw.rounded_rectangle([bx0, by0, bx1, bottom], radius=4, fill=color)
            _draw_centered(draw, (bx0 + bx1) / 2, by0 - 15, f"{val:.1f}%", f_val, (30, 41, 59))
        p50 = float(st.get("p50_e2e_ms", 0.0)) / 1000.0
        _draw_centered(draw, gx_center, bottom + 30, ARM_LABELS_ZH[arm], _font(20, bold=(arm == "Ours_mix")), (15, 23, 42))
        _draw_centered(draw, gx_center, bottom + 62, f"P50 {p50:.2f}s", _font(17), (100, 116, 139))

    img.save(out_path, dpi=(220, 220))


def _render_fig4_pareto(summary: dict[str, Any], out_path: Path) -> None:
    w, h = 1560, 880
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _font(32, bold=True)
    f_sub = _font(20)
    f_axis = _font(19)
    f_lbl = _font(18, bold=True)

    draw.text((80, 36), "图 4  八组实验综合质量（Task-F1）与中位延迟（P50）权衡图", font=f_title, fill=(24, 24, 27))
    draw.text((80, 82), "横轴为端到端 P50 延迟（越左越快），纵轴为兼顾精确命中/事实覆盖/安全拒答的 Task-F1（越高越优）", font=f_sub, fill=(100, 116, 139))

    left, top, right, bottom = 120, 175, 1460, 750
    points = []
    for arm in ARM_ORDER:
        st = summary["arms"].get(arm)
        if not st or not st.get("valid_rows"):
            continue
        x_val = float(st["p50_e2e_ms"]) / 1000.0
        y_val = float(st["task_f1"]) * 100.0
        points.append((arm, x_val, y_val))

    max_x = max([p[1] for p in points] + [5.2]) * 1.15
    min_y = max(60.0, math.floor(min(p[2] for p in points) / 5.0) * 5.0 - 2.0)
    max_y = max(92.0, math.ceil(max(p[2] for p in points)) + 2.0)

    y_tick_start = int(math.ceil(min_y / 2.0) * 2)
    for pct in range(y_tick_start, int(max_y) + 1, 2):
        y = bottom - (bottom - top) * ((pct - min_y) / (max_y - min_y))
        draw.line([(left, y), (right, y)], fill=(226, 232, 240), width=1)
        draw.text((54, y - 12), f"{pct}%", font=f_axis, fill=(100, 116, 139))

    step_x = 1.0 if max_x <= 10 else 2.0
    xv = 0.0
    while xv <= max_x:
        x = left + (right - left) * (xv / max_x)
        draw.line([(x, top), (x, bottom)], fill=(241, 245, 249), width=1)
        _draw_centered(draw, x, bottom + 24, f"{xv:.1f}s", f_axis, (100, 116, 139))
        xv += step_x

    draw.line([(left, bottom), (right, bottom)], fill=(71, 85, 105), width=2)
    draw.line([(left, top), (left, bottom)], fill=(71, 85, 105), width=2)

    colors = {
        "B1_Naive_Dense_RAG": (148, 163, 184),
        "B2_Hybrid_BM25_Rerank": (59, 130, 246),
        "B3_Vanilla_LightRAG": (245, 158, 11),
        "Ours_mix": (124, 58, 237),
        "Ours_naive": (16, 185, 129),
        "Ours_local": (236, 72, 153),
        "Ours_global": (239, 68, 68),
        "Ours_hybrid": (14, 165, 233),
    }

    label_offsets = {
        "B1_Naive_Dense_RAG": (-100, 56),
        "B2_Hybrid_BM25_Rerank": (-70, -56),
        "Ours_naive": (-40, 58),
        "B3_Vanilla_LightRAG": (-40, -56),
        "Ours_local": (-295, -24),
        "Ours_mix": (36, -64),
        "Ours_global": (-280, -86),
        "Ours_hybrid": (32, 42),
    }

    for arm, xv, yv in points:
        px = left + (right - left) * (xv / max_x)
        py = bottom - (bottom - top) * ((yv - min_y) / (max_y - min_y))
        r = 14 if arm == "Ours_mix" else 11
        col = colors.get(arm, (99, 102, 241))
        dx, dy = label_offsets.get(arm, (18, -20))
        tx = px + dx
        ty = py + dy
        draw.line([(px, py), (tx + (4 if dx >= 0 else -4), ty + 10)], fill=(148, 163, 184), width=2)
        draw.ellipse([px - r, py - r, px + r, py + r], fill=col, outline=(255, 255, 255), width=2)
        draw.text((tx, ty), f"{ARM_LABELS_ZH[arm]} ({yv:.1f}%, {xv:.2f}s)", font=f_lbl, fill=(15, 23, 42))

    _draw_centered(draw, (left + right) / 2, bottom + 64, "端到端中位响应时延 P50 (秒)", _font(21, bold=True), (30, 41, 59))
    img.save(out_path, dpi=(220, 220))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", default=str(RAW_PATH))
    parser.add_argument("--summary-out", default=str(SUMMARY_PATH))
    parser.add_argument("--charts-dir", default=str(CHARTS_DIR))
    parser.add_argument("--snapshot-label", default="统一知识库快照（1,194 子块）")
    parser.add_argument("--eval-label", default="140 题控制变量实测")
    parser.add_argument("--modes-sub-label", default="相同结构化改写与证据准入下，对比不同图谱检索路径在全量 140 题及跨文档多跳子集上的表现")
    parser.add_argument("--fig-prefix", default="thesis_")
    parser.add_argument("--no-charts", action="store_true")
    args = parser.parse_args()

    grouped = _load_deduped(Path(args.raw))
    summary: dict[str, Any] = {"arms": {}, "by_category": {}}
    for arm in ARM_ORDER:
        rows = grouped.get(arm, [])
        if not rows:
            continue
        summary["arms"][arm] = _compute_metrics(rows)
        by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_cat[str(r["category"])].append(r)
        summary["by_category"][arm] = {cat: _compute_metrics(by_cat[cat]) for cat in CAT_ORDER if by_cat.get(cat)}

    summary_out = Path(args.summary_out)
    summary_out.parent.mkdir(parents=True, exist_ok=True)
    summary_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for arm in ARM_ORDER:
        st = summary["arms"].get(arm)
        if not st:
            continue
        print(
            f"{arm:24s} valid={st['valid_rows']:3d}/{st['total_rows']:3d} err={st['errors']} "
            f"pos_ans={st['pos_answer_rate']*100:5.1f}% doc_hit={st['doc_exact_hit_rate']*100:5.1f}% "
            f"cov={st['fact_coverage']*100:5.1f}% neg_ref={st['neg_refusal_rate']*100:5.1f}% "
            f"F1={st['task_f1']*100:5.1f}% P50={st['p50_e2e_ms']:6.1f}ms"
        )

    if args.no_charts:
        return

    charts_dir = Path(args.charts_dir)
    charts_dir.mkdir(parents=True, exist_ok=True)
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    figs = [
        (
            f"{args.fig_prefix}fig1_baseline_comparison.png",
            lambda s, p: _render_fig1_baselines(s, p, eval_label=args.eval_label, snapshot_label=args.snapshot_label),
        ),
        (f"{args.fig_prefix}fig2_category_heatmap.png", _render_fig2_heatmap),
        (
            f"{args.fig_prefix}fig3_modes_ablation.png",
            lambda s, p: _render_fig3_modes(s, p, modes_sub_label=args.modes_sub_label),
        ),
        (f"{args.fig_prefix}fig4_quality_latency_pareto.png", _render_fig4_pareto),
    ]
    for fname, renderer in figs:
        target = charts_dir / fname
        renderer(summary, target)
        shutil.copy2(target, ARTIFACT_DIR / fname)
        print("Rendered chart:", target)


if __name__ == "__main__":
    main()
