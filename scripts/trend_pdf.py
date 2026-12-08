#!/usr/bin/env python3
import argparse
import json
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from fpdf import FPDF
from fpdf.enums import XPos, YPos

FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

DOMAIN_PALETTE = {
    "ai": {"accent": (37, 99, 235), "light": (239, 246, 255), "hex": "#2563EB", "badge": "AI & ML", "title_en": "Artificial Intelligence"},
    "space": {"accent": (109, 40, 217), "light": (245, 243, 255), "hex": "#6D28D9", "badge": "SPACE & ASTRO", "title_en": "Space & Astrophysics"},
    "robotics": {"accent": (5, 150, 105), "light": (236, 253, 245), "hex": "#059669", "badge": "ROBOTICS", "title_en": "Robotics"},
}

I18N = {
    "ru": {
        "brand_upper": "СПЕЙС, ЭЙАЙ, ДВА РОБОТА (@ai_and_robots)",
        "header_line": "Спейс, ЭйАй, два Робота (@ai_and_robots)  |  Что там по трендам ({badge})",
        "footer_line": "@ai_and_robots  •  Окно анализа: {period}  •  Стр. {page}",
        "banner_title": "Что там по трендам: {domain_title}",
        "banner_meta": "Окно анализа: {period} (21 день)  |  Проанализировано публикаций: {papers}",
        "sec_vector": "ГЛАВНЫЙ ВЕКТОР 3 НЕДЕЛЬ",
        "why_matters": "Почему это важно: {text}",
        "sec_stack": "НА ЧЁМ СТРОЯТ (ОПОРНЫЙ СТЕК И БАЗА)",
        "chart_w1": "Неделя 1 (W1)",
        "chart_w2": "Неделя 2 (W2)",
        "chart_w3": "Неделя 3 (W3, свежая)",
        "chart_xlabel": "Упоминаний в выборке за неделю",
        "chart_title": "Динамика опорного стека за 21 день (W1 -> W3)",
        "default_article_title": "Как это работает на практике",
        "sec_papers": "КЛЮЧЕВЫЕ РАБОТЫ И ПЕРВОИСТОЧНИКИ",
        "metric_label": "Цифра / эффект: {metric}",
    },
    "en": {
        "brand_upper": "SPACE, AI, TWO ROBOTS (@sa2r_eng)",
        "header_line": "Space, AI, Two Robots (@sa2r_eng)  |  Trend Watch ({badge})",
        "footer_line": "@sa2r_eng  •  Analysis window: {period}  •  Page {page}",
        "banner_title": "Trend Watch: {domain_title}",
        "banner_meta": "Analysis window: {period} (21 days)  |  Papers analyzed: {papers}",
        "sec_vector": "MAIN 3-WEEK VECTOR",
        "why_matters": "Why it matters: {text}",
        "sec_stack": "FOUNDATION STACK (WHAT BUILDERS USE)",
        "chart_w1": "Week 1 (W1)",
        "chart_w2": "Week 2 (W2)",
        "chart_w3": "Week 3 (W3, latest)",
        "chart_xlabel": "Weekly mentions in sample",
        "chart_title": "Foundation Stack Velocity over 21 Days (W1 -> W3)",
        "default_article_title": "How It Works in Practice",
        "sec_papers": "KEY PAPERS & PRIMARY SOURCES",
        "metric_label": "Key metric / impact: {metric}",
    },
}


def build_velocity_chart(clusters: dict, chart_path: str, hex_color: str, lang: str = "ru") -> bool:
    stack = clusters.get("foundation_stack", [])[:5]
    if not stack:
        return False

    t = I18N[lang]
    entities = [s["entity"] for s in stack][::-1]
    w1 = [s["weekly"]["W1"] for s in stack][::-1]
    w2 = [s["weekly"]["W2"] for s in stack][::-1]
    w3 = [s["weekly"]["W3"] for s in stack][::-1]

    y = range(len(entities))
    h = 0.25

    fig, ax = plt.subplots(figsize=(7.5, 2.8), dpi=180)
    ax.barh([i + h for i in y], w1, height=h, label=t["chart_w1"], color="#CBD5E1")
    ax.barh([i for i in y], w2, height=h, label=t["chart_w2"], color="#94A3B8")
    ax.barh([i - h for i in y], w3, height=h, label=t["chart_w3"], color=hex_color)

    ax.set_yticks(list(y))
    ax.set_yticklabels(entities, fontsize=9, fontweight="bold", color="#1E293B")
    ax.set_xlabel(t["chart_xlabel"], fontsize=8.5, color="#475569")
    ax.set_title(t["chart_title"], fontsize=10, fontweight="bold", color="#0F172A", pad=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.grid(axis="x", linestyle="--", alpha=0.4)
    ax.legend(loc="lower right", fontsize=8, frameon=True)

    plt.tight_layout()
    plt.savefig(chart_path)
    plt.close(fig)
    return True


class TrendPDF(FPDF):
    def __init__(self, issue_num: int, domain_badge: str, period_label: str, accent: tuple[int, int, int], lang: str = "ru"):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.issue_num = issue_num
        self.domain_badge = domain_badge
        self.period_label = period_label
        self.accent = accent
        self.lang = lang
        self.set_margins(14, 14, 14)
        self.add_font("DejaVu", "", FONT_REGULAR)
        self.add_font("DejaVu", "B", FONT_BOLD)
        self.set_auto_page_break(auto=True, margin=16)

    def header(self):
        if self.page_no() == 1:
            return
        t = I18N[self.lang]
        self.set_font("DejaVu", "", 8)
        self.set_text_color(100, 116, 139)
        self.cell(
            0, 6,
            t["header_line"].format(badge=self.domain_badge),
            align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT
        )
        self.ln(2)

    def footer(self):
        t = I18N[self.lang]
        self.set_y(-12)
        self.set_font("DejaVu", "", 8)
        self.set_text_color(148, 163, 184)
        self.cell(0, 6, t["footer_line"].format(period=self.period_label, page=self.page_no()), align="C")


def render_pdf(clusters_path: str, report_path: str, out_pdf_path: str, lang: str = "ru"):
    with open(clusters_path, "r", encoding="utf-8") as f:
        clusters = json.load(f)
    with open(report_path, "r", encoding="utf-8") as f:
        report = json.load(f)

    t = I18N[lang]
    domain = report.get("domain", clusters.get("domain", "ai"))
    pal = DOMAIN_PALETTE.get(domain, DOMAIN_PALETTE["ai"])
    accent = pal["accent"]
    light = pal["light"]

    issue_num = report.get("issue_number", clusters.get("issue_number", 1))
    default_period = f"{clusters['window']['from']} — {clusters['window']['to']}"
    if lang == "en":
        period_label = report.get("period_label_en") or default_period
        domain_title = report.get("domain_title_en") or pal["title_en"]
        mv = report.get("main_vector_en") or report["main_vector"]
        pillars = report.get("foundation_pillars_en") or report.get("foundation_pillars", [])
        article = report.get("article_en") or report.get("article", {})
    else:
        period_label = report.get("period_label") or default_period
        domain_title = report.get("domain_title_ru") or pal["badge"]
        mv = report["main_vector"]
        pillars = report.get("foundation_pillars", [])
        article = report.get("article", {})

    total_papers = clusters.get("total_papers", 0)

    chart_path = out_pdf_path + ".chart.png"
    has_chart = build_velocity_chart(clusters, chart_path, pal["hex"], lang=lang)

    pdf = TrendPDF(issue_num, pal["badge"], period_label, accent, lang=lang)
    pdf.add_page()
    w = pdf.epw

    # Top banner
    pdf.set_fill_color(*accent)
    pdf.rect(0, 0, 210, 34, style="F")
    pdf.set_xy(14, 7)
    pdf.set_font("DejaVu", "B", 9)
    pdf.set_text_color(224, 231, 255)
    pdf.cell(w, 5, f"{t['brand_upper']}  •  {pal['badge']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(14)
    pdf.set_font("DejaVu", "B", 16)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(w, 9, t["banner_title"].format(domain_title=domain_title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(14)
    pdf.set_font("DejaVu", "", 9)
    pdf.set_text_color(226, 232, 240)
    pdf.cell(w, 5, t["banner_meta"].format(period=period_label, papers=total_papers), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_xy(14, 40)

    # Block 1: Main Vector
    pdf.set_fill_color(*light)
    pdf.set_draw_color(*accent)
    pdf.set_font("DejaVu", "B", 10)
    pdf.set_text_color(*accent)
    pdf.cell(w, 6, t["sec_vector"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_font("DejaVu", "B", 12)
    pdf.set_text_color(15, 23, 42)
    pdf.multi_cell(w, 6.2, mv["headline"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(1.5)

    pdf.set_font("DejaVu", "", 9.5)
    pdf.set_text_color(51, 65, 85)
    pdf.multi_cell(w, 5.2, mv["summary"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if mv.get("why_it_matters"):
        pdf.ln(1.5)
        pdf.set_font("DejaVu", "B", 9.5)
        pdf.set_text_color(15, 23, 42)
        pdf.multi_cell(w, 5.2, t["why_matters"].format(text=mv["why_it_matters"]), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(4)

    # Block 2: Foundation Stack
    pdf.set_font("DejaVu", "B", 10)
    pdf.set_text_color(*accent)
    pdf.cell(w, 6, t["sec_stack"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(1)

    for pillar in pillars:
        pdf.set_font("DejaVu", "", 9.5)
        pdf.set_text_color(15, 23, 42)
        pdf.multi_cell(w, 5.2, f"• {pillar['name']} — {pillar['role']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)

    if has_chart and os.path.exists(chart_path):
        pdf.image(chart_path, x=14, w=w)
        pdf.ln(3)

    # Block 3: Deep-dive article
    if article:
        pdf.set_font("DejaVu", "B", 11)
        pdf.set_text_color(*accent)
        pdf.cell(w, 7, article.get("title", t["default_article_title"]), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1)

        for sec in article.get("sections", []):
            if sec.get("heading"):
                pdf.set_font("DejaVu", "B", 10)
                pdf.set_text_color(15, 23, 42)
                pdf.multi_cell(w, 5.5, sec["heading"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("DejaVu", "", 9.5)
            pdf.set_text_color(51, 65, 85)
            pdf.multi_cell(w, 5.2, sec["body"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(2.5)

    # Block 4: Key Papers
    papers = report.get("key_papers", [])
    if papers:
        pdf.ln(2)
        pdf.set_font("DejaVu", "B", 10.5)
        pdf.set_text_color(*accent)
        pdf.cell(w, 7, t["sec_papers"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1)

        for idx, p in enumerate(papers, 1):
            pdf.set_font("DejaVu", "B", 9.5)
            pdf.set_text_color(15, 23, 42)
            pdf.multi_cell(w, 5.2, f"{idx}. {p['title']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

            takeaway = (p.get("takeaway_en") if lang == "en" else p.get("takeaway")) or p.get("takeaway", "")
            pdf.set_font("DejaVu", "", 9)
            pdf.set_text_color(51, 65, 85)
            pdf.multi_cell(w, 4.8, takeaway, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

            metric = (p.get("key_metric_en") if lang == "en" else p.get("key_metric")) or p.get("key_metric")
            if metric:
                pdf.set_font("DejaVu", "B", 8.8)
                pdf.set_text_color(*accent)
                pdf.multi_cell(w, 4.8, t["metric_label"].format(metric=metric), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

            pdf.set_font("DejaVu", "", 8.5)
            pdf.set_text_color(37, 99, 235)
            pdf.cell(w, 4.8, p["url"], link=p["url"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(2.5)

    pdf.output(out_pdf_path)
    if os.path.exists(chart_path):
        os.remove(chart_path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clusters", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--lang", choices=["ru", "en"], default="ru")
    args = parser.parse_args()

    render_pdf(args.clusters, args.report, args.out, lang=args.lang)
    print(json.dumps({"status": "PDF_OK", "lang": args.lang, "pdf_path": args.out, "size_bytes": os.path.getsize(args.out)}))


if __name__ == "__main__":
    main()
