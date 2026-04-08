#!/usr/bin/env python3
"""
UK Asset Management Daily News Aggregator

Fetches and displays the latest news from key UK asset management
industry sources including regulators, trade press, and institutional media.

Usage:
    python asset_news.py                  # Last 24 hours
    python asset_news.py --days 2         # Last 48 hours
    python asset_news.py --save           # Also save to HTML file
    python asset_news.py --all            # Show all articles (no relevance filter)
    python asset_news.py --min-score 20   # Only show articles scoring >= 20
"""

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text

console = Console(highlight=False)

# ─── Sources ──────────────────────────────────────────────────────────────────

NEWS_SOURCES = [
    # Regulator
    {
        "name": "FCA",
        "url": "https://www.fca.org.uk/news/rss.xml",
        "category": "Regulator",
    },
    # Institutional / pension
    {
        "name": "IPE",
        "url": "https://www.ipe.com/rss/news",
        "category": "Institutional",
    },
    {
        "name": "Pensions Expert",
        "url": "https://www.pensions-expert.com/feed/",
        "category": "Institutional",
    },
    # UK trade press – asset / wealth management
    {
        "name": "Investment Week",
        "url": "https://www.investmentweek.co.uk/feeds/rss",
        "category": "Trade Press",
    },
    {
        "name": "Citywire Wealth Manager",
        "url": "https://citywire.com/wealth-manager/rss",
        "category": "Trade Press",
    },
    {
        "name": "Citywire New Model Adviser",
        "url": "https://citywire.com/new-model-adviser/rss",
        "category": "Trade Press",
    },
    {
        "name": "FT Adviser",
        "url": "https://www.ftadviser.com/rss/",
        "category": "Trade Press",
    },
    {
        "name": "Money Marketing",
        "url": "https://www.moneymarketing.co.uk/feed/",
        "category": "Trade Press",
    },
    {
        "name": "Professional Adviser",
        "url": "https://www.professionaladviser.com/feed",
        "category": "Trade Press",
    },
    {
        "name": "Funds Europe",
        "url": "https://www.funds-europe.com/feed/",
        "category": "Trade Press",
    },
    # Broader financial / mainstream UK
    {
        "name": "Reuters Business",
        "url": "https://feeds.reuters.com/reuters/businessNews",
        "category": "Mainstream",
    },
    {
        "name": "This is Money",
        "url": "https://www.thisismoney.co.uk/money/investing/index.rss",
        "category": "Mainstream",
    },
]

# ─── Relevance scoring ────────────────────────────────────────────────────────

_HIGH_KEYWORDS = [
    "asset management", "asset manager", "fund manager", "fund management",
    "investment manager", "investment management", "AUM", "assets under management",
    "investment association", "UCITS", "AIFMD", "AIFM", "MiFID", "COLL",
    "ESG", "sustainable finance", "stewardship", "engagement",
    "wealth manager", "wealth management", "discretionary", "DFM",
    "pension fund", "defined benefit", "defined contribution", "DB scheme",
    "multi-asset", "fund launch", "fund closure", "fund merger",
    "platform", "model portfolio", "passive", "active management",
    "alternative investment", "private equity", "private credit",
    "fixed income", "equity fund", "bond fund",
    "regulatory update", "consultation paper", "FCA", "PRA",
]

_UK_KEYWORDS = [
    "UK", "United Kingdom", "Britain", "British", "London",
    "City of London", "Edinburgh", "Manchester",
    "FCA", "PRA", "Bank of England", "HM Treasury",
    "Investment Association", "PLSA", "ABI", "CISI", "PIMFA",
]


def _score(text: str) -> int:
    t = text.lower()
    score = 0
    for kw in _HIGH_KEYWORDS:
        if kw.lower() in t:
            score += 10
    for kw in _UK_KEYWORDS:
        if kw.lower() in t:
            score += 5
    return min(score, 100)


# ─── Fetching ─────────────────────────────────────────────────────────────────

_HEADERS = {"User-Agent": "UK-AssetNews-Aggregator/1.0 (+https://github.com/hoennis/hugh-s-new-toy)"}
_TIMEOUT = 12


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _parse_rfc822(date_str: str) -> datetime | None:
    """Parse RFC 822 date (used in RSS 2.0)."""
    try:
        dt = parsedate_to_datetime(date_str)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _parse_iso8601(date_str: str) -> datetime | None:
    """Parse ISO 8601 date (used in Atom feeds)."""
    try:
        date_str = date_str.rstrip("Z").replace("T", " ")
        # Handle +HH:MM offset
        date_str = re.sub(r"([+-]\d{2}):(\d{2})$", r"\1\2", date_str)
        dt = datetime.strptime(date_str[:19], "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _parse_date_str(date_str: str | None) -> datetime | None:
    if not date_str:
        return None
    date_str = date_str.strip()
    if "T" in date_str or (len(date_str) > 10 and date_str[4] == "-"):
        return _parse_iso8601(date_str)
    return _parse_rfc822(date_str)


# Namespaces used in Atom feeds
_ATOM_NS = "http://www.w3.org/2005/Atom"
_ATOM = f"{{{_ATOM_NS}}}"


def _parse_rss_feed(root: ET.Element) -> list[dict]:
    """Parse RSS 2.0 feed."""
    items = root.findall(".//item")
    results = []
    for item in items:
        def t(tag: str) -> str:
            el = item.find(tag)
            return el.text or "" if el is not None and el.text else ""

        results.append({
            "title": t("title"),
            "link": t("link"),
            "summary": t("description"),
            "date_str": t("pubDate") or t("dc:date"),
        })
    return results


def _parse_atom_feed(root: ET.Element) -> list[dict]:
    """Parse Atom feed."""
    entries = root.findall(f"{_ATOM}entry")
    results = []
    for entry in entries:
        def t(tag: str) -> str:
            el = entry.find(f"{_ATOM}{tag}")
            return (el.text or "").strip() if el is not None else ""

        link_el = entry.find(f"{_ATOM}link[@rel='alternate']") or entry.find(f"{_ATOM}link")
        link = link_el.get("href", "") if link_el is not None else ""

        summary = t("summary") or t("content")
        results.append({
            "title": t("title"),
            "link": link,
            "summary": summary,
            "date_str": t("published") or t("updated"),
        })
    return results


def fetch_source(source: dict, cutoff: datetime) -> tuple[list[dict], bool]:
    """Return (articles, success). Articles newer than cutoff only."""
    try:
        r = requests.get(source["url"], headers=_HEADERS, timeout=_TIMEOUT)
        r.raise_for_status()
        content = r.content
    except Exception:
        return [], False

    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return [], False

    # Detect feed type
    tag = root.tag.lower()
    if "feed" in tag or _ATOM_NS in root.tag:
        raw_items = _parse_atom_feed(root)
    else:
        raw_items = _parse_rss_feed(root)

    if not raw_items:
        return [], False

    articles = []
    for item in raw_items:
        pub = _parse_date_str(item.get("date_str"))
        if pub and pub < cutoff:
            continue

        title = _strip_html(item.get("title") or "Untitled")
        summary = _strip_html(item.get("summary") or "")
        if len(summary) > 350:
            summary = summary[:347] + "..."
        link = item.get("link") or ""

        articles.append({
            "title": title,
            "summary": summary,
            "link": link,
            "pub_date": pub,
            "source": source["name"],
            "category": source["category"],
            "score": _score(f"{title} {summary}"),
        })

    return articles, True


# ─── Deduplication ────────────────────────────────────────────────────────────

def _title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())[:60]


def deduplicate(articles: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for a in articles:
        k = _title_key(a["title"])
        if k not in seen:
            seen.add(k)
            out.append(a)
    return out


# ─── Display ──────────────────────────────────────────────────────────────────

_CAT_STYLE = {
    "Regulator":  "bold red",
    "Institutional": "bold magenta",
    "Trade Press": "bold blue",
    "Mainstream":  "bold green",
}

_CAT_ORDER = ["Regulator", "Institutional", "Trade Press", "Mainstream"]


def _fmt_date(dt: datetime | None) -> str:
    if not dt:
        return ""
    now = datetime.now(timezone.utc)
    delta = now - dt
    if delta.total_seconds() < 3600:
        mins = int(delta.total_seconds() / 60)
        return f"{mins}m ago"
    if delta.total_seconds() < 86400:
        hrs = int(delta.total_seconds() / 3600)
        return f"{hrs}h ago"
    return dt.strftime("%d %b")


def display(articles: list[dict], failed: list[str], lookback_hours: int) -> None:
    today = datetime.now().strftime("%A, %d %B %Y")
    period = f"last {lookback_hours}h" if lookback_hours != 24 else "today"

    console.print()
    console.print(Panel(
        f"[bold white]UK Asset Management Industry[/bold white]\n"
        f"[dim]Daily news briefing · {today} · {period}[/dim]",
        style="blue",
        padding=(1, 6),
    ))
    console.print()

    if not articles:
        console.print("[yellow]  No articles found for the selected period.[/yellow]")
        if failed:
            console.print(
                f"  [dim yellow]Could not reach: {', '.join(failed)}[/dim yellow]\n"
                "  [dim]Check your internet connection or try --days 7 for a wider range.[/dim]"
            )
        console.print()
        return

    total = 0
    for cat in _CAT_ORDER:
        cat_articles = [a for a in articles if a["category"] == cat]
        if not cat_articles:
            continue

        style = _CAT_STYLE.get(cat, "bold white")
        console.rule(f"[{style}]{cat}[/{style}]", style="dim")
        console.print()

        for a in cat_articles[:12]:
            age = _fmt_date(a["pub_date"])
            score_badge = f"[dim]score {a['score']}[/dim]  " if a["score"] > 0 else ""
            header = Text()
            header.append(a["title"], style=style.replace("bold ", "bold "))

            body_lines = []
            if a["summary"]:
                body_lines.append(a["summary"])
            body_lines.append(f"[dim cyan]{a['link']}[/dim cyan]")

            console.print(Panel(
                "\n".join(body_lines),
                title=header,
                subtitle=f"[dim]{a['source']}  {age}  {score_badge}[/dim]",
                border_style=style.replace("bold ", ""),
                padding=(0, 1),
            ))
            console.print()
            total += 1

    console.rule(style="dim")
    active_sources = len({a["source"] for a in articles})
    console.print(
        f"  [dim]{total} articles · {active_sources} sources active[/dim]",
        justify="left",
    )
    if failed:
        console.print(
            f"  [dim yellow]Unavailable: {', '.join(failed)}[/dim yellow]",
            justify="left",
        )
    console.print()


# ─── HTML export ──────────────────────────────────────────────────────────────

def save_html(articles: list[dict], path: Path) -> None:
    today = datetime.now().strftime("%A, %d %B %Y")
    rows = ""
    for cat in _CAT_ORDER:
        cat_articles = [a for a in articles if a["category"] == cat]
        if not cat_articles:
            continue
        cat_color = {"Regulator": "#e74c3c", "Institutional": "#9b59b6",
                     "Trade Press": "#2980b9", "Mainstream": "#27ae60"}.get(cat, "#333")
        rows += f'<h2 style="color:{cat_color};border-bottom:2px solid {cat_color};padding-bottom:4px">{cat}</h2>\n'
        for a in cat_articles[:12]:
            age = _fmt_date(a["pub_date"])
            rows += f"""<div class="article">
  <h3><a href="{a['link']}" target="_blank">{a['title']}</a></h3>
  <p class="meta">{a['source']} &middot; {age}</p>
  <p>{a['summary']}</p>
</div>\n"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>UK Asset Management News – {today}</title>
<style>
  body {{ font-family: Georgia, serif; max-width: 900px; margin: 40px auto; padding: 0 20px; color: #222; background: #fafafa; }}
  h1 {{ font-size: 1.8rem; color: #1a237e; }}
  .subtitle {{ color: #666; margin-top: -10px; font-size: 0.95rem; }}
  h2 {{ font-size: 1.2rem; margin-top: 2rem; }}
  .article {{ background: #fff; border-radius: 6px; padding: 16px 20px; margin: 12px 0; box-shadow: 0 1px 3px rgba(0,0,0,.1); }}
  .article h3 {{ margin: 0 0 4px; font-size: 1rem; }}
  .article h3 a {{ color: #1a237e; text-decoration: none; }}
  .article h3 a:hover {{ text-decoration: underline; }}
  .meta {{ color: #888; font-size: 0.82rem; margin: 0 0 8px; }}
  .article p:last-child {{ margin: 0; font-size: 0.9rem; color: #444; }}
  footer {{ margin-top: 40px; font-size: 0.8rem; color: #999; text-align: center; }}
</style>
</head>
<body>
<h1>UK Asset Management Industry</h1>
<p class="subtitle">Daily news briefing &middot; {today}</p>
{rows}
<footer>Generated by asset_news.py &middot; {len(articles)} articles</footer>
</body>
</html>"""
    path.write_text(html, encoding="utf-8")


# ─── Entry point ──────────────────────────────────────────────────────────────

_DEMO_ARTICLES = [
    {
        "title": "FCA publishes new sustainability disclosure requirements for asset managers",
        "summary": "The Financial Conduct Authority has released final rules under its Sustainability Disclosure Requirements (SDR) framework, requiring UK-authorised investment managers to disclose product-level sustainability information from Q3 2026.",
        "link": "https://www.fca.org.uk/news/press-releases/example",
        "pub_date": datetime.now(timezone.utc) - timedelta(hours=2),
        "source": "FCA",
        "category": "Regulator",
        "score": 80,
    },
    {
        "title": "Investment Association reports record £1.4tn in sustainable fund assets",
        "summary": "UK fund industry body the Investment Association today reported that assets in responsible investment funds reached a record high, driven by strong inflows into fixed income ESG strategies.",
        "link": "https://www.investmentassociation.org/example",
        "pub_date": datetime.now(timezone.utc) - timedelta(hours=4),
        "source": "Investment Week",
        "category": "Trade Press",
        "score": 70,
    },
    {
        "title": "Schroders names new head of UK institutional distribution",
        "summary": "Schroders has appointed a new head of UK institutional distribution as the asset manager seeks to grow its pension fund client base amid intensifying competition from US managers entering the market.",
        "link": "https://www.investmentweek.co.uk/example",
        "pub_date": datetime.now(timezone.utc) - timedelta(hours=6),
        "source": "Investment Week",
        "category": "Trade Press",
        "score": 65,
    },
    {
        "title": "UK pension funds accelerate shift to private markets",
        "summary": "A new survey by the PLSA shows that 68% of UK defined benefit pension schemes plan to increase allocations to private equity and infrastructure over the next 12 months, citing return enhancement and diversification.",
        "link": "https://www.ipe.com/example",
        "pub_date": datetime.now(timezone.utc) - timedelta(hours=8),
        "source": "IPE",
        "category": "Institutional",
        "score": 75,
    },
    {
        "title": "Bank of England flags liquidity concerns in open-ended funds",
        "summary": "The Bank of England's Financial Policy Committee has reiterated concerns about liquidity mismatch in daily-dealt open-ended funds investing in illiquid assets, signalling potential future regulatory intervention.",
        "link": "https://www.bankofengland.co.uk/example",
        "pub_date": datetime.now(timezone.utc) - timedelta(hours=10),
        "source": "FCA",
        "category": "Regulator",
        "score": 85,
    },
    {
        "title": "Abrdn cuts DFM fees in bid to win back adviser clients",
        "summary": "Abrdn has reduced charges on its discretionary fund management (DFM) service in a move analysts say reflects heightened price competition in the UK wealth management market.",
        "link": "https://www.citywire.com/example",
        "pub_date": datetime.now(timezone.utc) - timedelta(hours=12),
        "source": "Citywire Wealth Manager",
        "category": "Trade Press",
        "score": 60,
    },
]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="UK Asset Management daily news aggregator"
    )
    parser.add_argument(
        "--days", type=float, default=1.0,
        help="How many days back to look (default: 1)"
    )
    parser.add_argument(
        "--save", action="store_true",
        help="Save output to an HTML file in the current directory"
    )
    parser.add_argument(
        "--all", dest="show_all", action="store_true",
        help="Show all articles regardless of relevance score"
    )
    parser.add_argument(
        "--min-score", type=int, default=0,
        help="Minimum relevance score to include (0–100, default: 0)"
    )
    parser.add_argument(
        "--demo", action="store_true",
        help="Show a demo with sample articles (no internet required)"
    )
    parser.add_argument(
        "--debug", action="store_true",
        help="Show per-source fetch status"
    )
    args = parser.parse_args()

    if args.demo:
        display(_DEMO_ARTICLES, [], 24)
        return

    lookback_hours = int(args.days * 24)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)

    console.print(f"[dim]Fetching from {len(NEWS_SOURCES)} sources…[/dim]")

    all_articles: list[dict] = []
    failed: list[str] = []

    for source in NEWS_SOURCES:
        articles, ok = fetch_source(source, cutoff)
        if not ok:
            failed.append(source["name"])
            if args.debug:
                console.print(f"  [dim red]FAIL[/dim red] [dim]{source['name']}[/dim]")
        else:
            if args.debug:
                console.print(f"  [dim green]OK[/dim green]   [dim]{source['name']} ({len(articles)} articles)[/dim]")
        all_articles.extend(articles)

    articles = deduplicate(all_articles)

    if not args.show_all:
        articles = [a for a in articles if a["score"] >= args.min_score]

    # Sort: score descending, then date descending
    articles.sort(
        key=lambda a: (
            a["score"],
            a["pub_date"] or datetime.min.replace(tzinfo=timezone.utc),
        ),
        reverse=True,
    )

    display(articles, failed, lookback_hours)

    if args.save:
        date_str = datetime.now().strftime("%Y-%m-%d")
        out_path = Path(f"asset_news_{date_str}.html")
        save_html(articles, out_path)
        console.print(f"[green]  Saved to {out_path}[/green]\n")


if __name__ == "__main__":
    main()
