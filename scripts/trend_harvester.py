#!/usr/bin/env python3
import argparse
import json
import math
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone

import numpy as np
from sklearn.cluster import AgglomerativeClustering
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer

DB_PATH = "/opt/hermes/data/editorial.db"

DOMAIN_EXTRA_STOPWORDS = {
    "model", "models", "learning", "method", "methods", "approach", "approaches",
    "based", "using", "data", "dataset", "datasets", "task", "tasks",
    "performance", "propose", "proposed", "results", "show", "paper", "new",
    "framework", "system", "systems", "network", "networks", "training",
    "neural", "deep", "large", "state", "art", "sota", "existing", "novel",
    "achieve", "achieves", "demonstrate", "experiments", "evaluation", "benchmark"
}

DOMAIN_CONFIG = {
    "ai": {
        "arxiv_query": "(cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV)",
        "use_hf": True,
        "stack_entities": [
            ("Qwen-2.5 / Qwen-3", r"\bQwen[- ]?[23](?:\.\d)?\b"),
            ("Llama-3 / Llama-4", r"\bLlama[- ]?[34]\b"),
            ("DeepSeek-R1 / V3", r"\bDeepSeek[- ]?[RV]\d?\b"),
            ("GRPO / RLVR", r"\b(?:GRPO|RLVR)\b"),
            ("RLHF / DPO", r"\b(?:RLHF|DPO)\b"),
            ("LoRA / PEFT", r"\b(?:LoRA|QLoRA|PEFT)\b"),
            ("Mixture-of-Experts (MoE)", r"\b(?:MoE|Mixture[- ]of[- ]Experts)\b"),
            ("KV-Cache Compression", r"\bKV[- ]?cache\b"),
            ("Diffusion / Flow Matching", r"\b(?:Diffusion|Flow Matching)\b"),
            ("RAG / GraphRAG", r"\b(?:GraphRAG|RAG)\b"),
            ("Agentic Workflows / MCP", r"\b(?:Agentic|MCP|Model Context Protocol)\b"),
            ("Test-Time Scaling / Compute", r"\bTest[- ]Time\b"),
            ("vLLM / FlashAttention", r"\b(?:vLLM|FlashAttention)\b"),
        ],
    },
    "space": {
        "arxiv_query": "(cat:astro-ph.EP OR cat:astro-ph.IM OR cat:astro-ph.HE OR cat:physics.space-ph)",
        "use_hf": False,
        "stack_entities": [
            ("JWST (NIRSpec / MIRI)", r"\b(?:JWST|James Webb|NIRSpec|MIRI)\b"),
            ("Gaia", r"\bGaia\b"),
            ("TESS", r"\bTESS\b"),
            ("Euclid", r"\bEuclid\b"),
            ("Vera Rubin / LSST", r"\b(?:Vera Rubin|LSST)\b"),
            ("ALMA", r"\bALMA\b"),
            ("DESI", r"\bDESI\b"),
            ("LIGO / Gravitational Waves", r"\b(?:LIGO|Virgo|KAGRA)\b"),
            ("Hubble (HST)", r"\b(?:Hubble|HST)\b"),
            ("Chandra / XMM-Newton", r"\b(?:Chandra|XMM-Newton)\b"),
            ("CubeSat / SmallSat", r"\b(?:CubeSat|SmallSat)\b"),
            ("Starship / Reusable Launch", r"\b(?:Starship|Falcon 9)\b"),
        ],
    },
    "robotics": {
        "arxiv_query": "cat:cs.RO",
        "use_hf": True,
        "stack_entities": [
            ("VLA (Vision-Language-Action)", r"\b(?:VLA|Vision[- ]Language[- ]Action|OpenVLA)\b"),
            ("Diffusion Policy / Flow Matching", r"\b(?:Diffusion Policy|Flow Matching)\b"),
            ("Isaac Lab / Isaac Gym", r"\bIsaac (?:Lab|Gym|Sim)\b"),
            ("MuJoCo", r"\bMuJoCo\b"),
            ("Sim-to-Real", r"\bSim[- ]to[- ]Real\b"),
            ("Humanoid Platforms", r"\bHumanoid\b"),
            ("3D Gaussian Splatting (3DGS)", r"\b(?:Gaussian Splatting|3DGS)\b"),
            ("SLAM / Visual Odometry", r"\b(?:SLAM|Visual Odometry)\b"),
            ("Tactile Sensing", r"\bTactile\b"),
            ("Teleoperation", r"\bTeleoperation\b"),
            ("NVIDIA GR00T", r"\bGR00T\b"),
            ("ROS 2", r"\bROS ?2\b"),
        ],
    },
}


def get_cycle_state(db_path: str, override_domain: str | None = None):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM trend_cycle_state WHERE id = 1").fetchone()
    if not row:
        raise RuntimeError("trend_cycle_state not initialized in editorial.db")
    cycle_order = json.loads(row["cycle_order"])
    idx = row["current_index"] % len(cycle_order)
    domain = override_domain or cycle_order[idx]
    issue_number = row["issue_number"]
    window_days = row["window_days"]

    past = conn.execute(
        "SELECT issue_number, window_from, window_to, main_trend_title "
        "FROM trend_issues WHERE domain = ? ORDER BY issue_number DESC LIMIT 3",
        (domain,),
    ).fetchall()
    conn.close()
    return {
        "domain": domain,
        "issue_number": issue_number,
        "window_days": window_days,
        "past_issues": [dict(p) for p in past],
    }


def fetch_arxiv_window(base_query: str, w_start: datetime, w_end: datetime, week_idx: int, per_week: int = 160) -> list[dict]:
    """Забирает равномерный срез статей конкретной недели через submittedDate:[FROM TO TO]."""
    d_from = w_start.strftime("%Y%m%d%H%M")
    d_to = w_end.strftime("%Y%m%d%H%M")
    full_query = f"{base_query} AND submittedDate:[{d_from} TO {d_to}]"

    params = urllib.parse.urlencode({
        "search_query": full_query,
        "start": 0,
        "max_results": per_week,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    })
    url = f"http://export.arxiv.org/api/query?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "SPAi2R-TrendHarvester/1.2"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        xml_data = resp.read()

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml_data)
    papers = []
    for entry in root.findall("atom:entry", ns):
        raw_id = entry.findtext("atom:id", default="", namespaces=ns).strip()
        if "/abs/" not in raw_id:
            continue
        arxiv_id = raw_id.split("/abs/")[-1].split("v")[0]
        pub_str = entry.findtext("atom:published", default="", namespaces=ns).strip()
        pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
        title = re.sub(r"\s+", " ", entry.findtext("atom:title", default="", namespaces=ns)).strip()
        abstract = re.sub(r"\s+", " ", entry.findtext("atom:summary", default="", namespaces=ns)).strip()

        papers.append({
            "id": arxiv_id,
            "title": title,
            "abstract": abstract,
            "published": pub_dt.strftime("%Y-%m-%d"),
            "published_ts": pub_dt.timestamp(),
            "week_idx": week_idx,
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "upvotes": 0,
            "has_code": bool(re.search(r"github\.com|huggingface\.co|project page|code is available", abstract, re.I)),
        })
    return papers


def fetch_hf_upvotes(start_dt: datetime, end_dt: datetime) -> dict[str, dict]:
    """Подтягивает upvotes и github-ссылки с HuggingFace Daily Papers за окно 21 день."""
    hf_map: dict[str, dict] = {}
    cur = start_dt.date()
    end_date = end_dt.date()
    while cur <= end_date:
        url = f"https://huggingface.co/api/daily_papers?date={cur.isoformat()}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SPAi2R-TrendHarvester/1.2"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                items = json.loads(resp.read().decode("utf-8"))
            for item in items:
                paper = item.get("paper") or {}
                pid = str(paper.get("id", "")).split("v")[0]
                ups = int(paper.get("upvotes") or item.get("numUpvotes") or 0)
                gh = paper.get("githubRepo") or ""
                if pid:
                    prev = hf_map.get(pid, {"upvotes": 0, "github": ""})
                    hf_map[pid] = {
                        "upvotes": max(prev["upvotes"], ups),
                        "github": gh or prev["github"],
                    }
        except Exception:
            pass
        cur += timedelta(days=1)
    return hf_map


def analyze_papers(papers: list[dict], domain: str, start_dt: datetime, end_dt: datetime, window_days: int) -> dict:
    cfg = DOMAIN_CONFIG[domain]
    weekly_totals = [0, 0, 0]

    stack_counts = Counter()
    stack_weekly = {label: [0, 0, 0] for label, _ in cfg["stack_entities"]}

    for p in papers:
        wb = p["week_idx"]
        weekly_totals[wb] += 1
        blob = f"{p['title']} {p['abstract']}"
        for label, pat in cfg["stack_entities"]:
            if re.search(pat, blob, re.I):
                stack_counts[label] += 1
                stack_weekly[label][wb] += 1

    foundation_stack = []
    for label, _ in cfg["stack_entities"]:
        cnt = stack_counts[label]
        if cnt >= 2:
            w = stack_weekly[label]
            foundation_stack.append({
                "entity": label,
                "mentions": cnt,
                "weekly": {"W1": w[0], "W2": w[1], "W3": w[2]},
            })
    foundation_stack.sort(key=lambda x: (x["mentions"], x["weekly"]["W3"]), reverse=True)

    stop_words = list(ENGLISH_STOP_WORDS.union(DOMAIN_EXTRA_STOPWORDS))
    raw_texts = [f"{p['title']}. {p['title']}. {p['title']}. {p['abstract']}" for p in papers]
    kw_vec = TfidfVectorizer(
        max_features=2500,
        stop_words=stop_words,
        ngram_range=(1, 2),
        token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9-]{2,}\b",
        min_df=2,
        max_df=0.35,
    )
    X_raw = kw_vec.fit_transform(raw_texts)
    raw_terms = np.array(kw_vec.get_feature_names_out())

    # Выделяем топ-8 ключевых слов для каждой статьи и кластеризуем строго по ним
    keyword_docs = []
    for i, p in enumerate(papers):
        row = X_raw[i].toarray().ravel()
        top_idx = row.argsort()[::-1][:8]
        kws = [str(raw_terms[j]) for j in top_idx if row[j] > 0]
        p["keywords"] = kws
        keyword_docs.append(" ".join(kws))

    vec = TfidfVectorizer(binary=True, token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9-]{2,}\b", min_df=2)
    X = vec.fit_transform(keyword_docs)
    feature_names = np.array(vec.get_feature_names_out())

    n_clusters = max(8, min(18, len(papers) // 25))
    clustering = AgglomerativeClustering(n_clusters=n_clusters, metric="euclidean", linkage="ward")
    labels = clustering.fit_predict(X.toarray())

    clusters_out = []
    for cid in range(n_clusters):
        idxs = [i for i, lbl in enumerate(labels) if lbl == cid]
        if len(idxs) < 4:
            continue

        c_papers = [papers[i] for i in idxs]
        w_trend = [0, 0, 0]
        for cp in c_papers:
            w_trend[cp["week_idx"]] += 1

        centroid = np.asarray(X[idxs].mean(axis=0)).ravel()
        top_term_idxs = centroid.argsort()[::-1][:7]
        top_terms = [str(feature_names[ti]) for ti in top_term_idxs if centroid[ti] > 0]

        prev_avg = max(1.0, (w_trend[0] + w_trend[1]) / 2.0)
        growth_ratio = round(w_trend[2] / prev_avg, 2)
        total_upvotes = sum(cp["upvotes"] for cp in c_papers)
        trend_score = round(len(c_papers) * 0.5 + growth_ratio * 6.0 + math.log1p(total_upvotes) * 2.0, 2)

        c_papers.sort(key=lambda x: (x["upvotes"], int(x["has_code"]), x["published_ts"]), reverse=True)
        reps = [
            {
                "id": cp["id"],
                "title": cp["title"],
                "published": cp["published"],
                "url": cp["url"],
                "github": cp.get("github", ""),
                "upvotes": cp["upvotes"],
                "has_code": cp["has_code"],
                "keywords": cp["keywords"],
                "abstract": cp["abstract"][:600],
            }
            for cp in c_papers[:5]
        ]

        clusters_out.append({
            "cluster_id": cid,
            "size": len(c_papers),
            "weekly_trend": {"W1": w_trend[0], "W2": w_trend[1], "W3": w_trend[2]},
            "growth_ratio_w3": growth_ratio,
            "total_upvotes": total_upvotes,
            "trend_score": trend_score,
            "top_terms": top_terms,
            "representative_papers": reps,
        })

    clusters_out.sort(key=lambda c: c["trend_score"], reverse=True)

    return {
        "domain": domain,
        "window": {
            "from": start_dt.strftime("%Y-%m-%d"),
            "to": end_dt.strftime("%Y-%m-%d"),
            "days": window_days,
        },
        "total_papers": len(papers),
        "weekly_totals": {"W1": weekly_totals[0], "W2": weekly_totals[1], "W3": weekly_totals[2]},
        "foundation_stack": foundation_stack[:10],
        "top_clusters": clusters_out[:7],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--domain", choices=["ai", "space", "robotics"], default=None)
    parser.add_argument("--per-week", type=int, default=160)
    args = parser.parse_args()

    state = get_cycle_state(DB_PATH, args.domain)
    domain = state["domain"]
    issue_num = state["issue_number"]
    window_days = state["window_days"]

    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(days=window_days)
    step = timedelta(days=window_days / 3.0)

    cfg = DOMAIN_CONFIG[domain]
    seen_ids = set()
    papers = []

    for w_idx in range(3):
        w_s = start_dt + step * w_idx
        w_e = start_dt + step * (w_idx + 1)
        batch = fetch_arxiv_window(cfg["arxiv_query"], w_s, w_e, week_idx=w_idx, per_week=args.per_week)
        for p in batch:
            if p["id"] not in seen_ids:
                seen_ids.add(p["id"])
                papers.append(p)
        if w_idx < 2:
            time.sleep(1.5)

    if cfg["use_hf"] and papers:
        hf_map = fetch_hf_upvotes(start_dt, end_dt)
        for p in papers:
            if p["id"] in hf_map:
                p["upvotes"] = hf_map[p["id"]]["upvotes"]
                p["github"] = hf_map[p["id"]]["github"]
                if p["github"]:
                    p["has_code"] = True

    if len(papers) < 10:
        raise RuntimeError(f"Too few papers fetched for {domain}: {len(papers)}")

    summary = analyze_papers(papers, domain, start_dt, end_dt, window_days)
    summary["issue_number"] = issue_num
    summary["past_issues_same_domain"] = state["past_issues"]

    out_dir = f"/opt/hermes/tmp_trends/issue_{issue_num:02d}_{domain}"
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "clusters.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(json.dumps({
        "status": "OK",
        "issue_number": issue_num,
        "domain": domain,
        "total_papers": summary["total_papers"],
        "weekly_totals": summary["weekly_totals"],
        "clusters_path": out_path,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
