"""Semantic Category & Subcategory classification for documents, PDFs, links, and notes."""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path


# Ordered primary categories -> subcategories (rendered in Dashboard & Edit dialogs)
CATEGORY_TAXONOMY: dict[str, tuple[str, ...]] = {
    "CA Final": (
        "Direct & International Tax",
        "GST & Indirect Tax",
        "Audit & Assurance",
        "FR & Ind AS",
        "AFM & Corporate Law",
        "Amendments & Revision",
        "Study Materials",
    ),
    "CFA & Investing": (
        "Equity & Valuation",
        "Derivatives & Fixed Income",
        "Quant, Econ & Portfolio",
        "Markets & Investing",
        "CFA Prep",
    ),
    "Work & Client Ops": (
        "BUSY Formats & ERP",
        "Client Compliance & Filings",
        "Excel & Productivity",
        "General Work",
    ),
    "Career & Resumes": (
        "Resumes & CVs",
        "Job Search & Interviews",
        "Certificates & Marks",
    ),
    "Tech, AI & Dev": (
        "AI & Prompting",
        "Software & Coding",
        "Hardware & Laptops",
    ),
    "Lifestyle & Personal": (
        "Travel & Bookings",
        "Food & Recipes",
        "Shopping & Deals",
        "Personal & Documents",
    ),
    "Saved Media": (
        "YouTube Videos & Shorts",
        "Instagram Reels",
        "Instagram Reels (Untagged)",
        "LinkedIn Posts",
        "Web Bookmarks",
        "Quick Mobile Notes",
    ),
    "General Documents": (
        "PDF Documents",
        "Spreadsheets",
        "Word & Presentations",
        "Notes & Files",
    ),
}

CATEGORY_ACCENTS: dict[str, str] = {
    "CA Final": "#3B82F6",
    "CFA & Investing": "#10B981",
    "Work & Client Ops": "#F59E0B",
    "Career & Resumes": "#8B5CF6",
    "Tech, AI & Dev": "#06B6D4",
    "Lifestyle & Personal": "#EC4899",
    "Saved Media": "#6366F1",
    "General Documents": "#64748B",
}

# Weighted keyword rules: (category, subcategory, tuple[(keyword_or_phrase, weight), ...])
_RULES: tuple[tuple[str, str, tuple[tuple[str, int], ...]], ...] = (
    # ── CA Final ───────────────────────────────────────────────────────────────
    (
        "CA Final",
        "GST & Indirect Tax",
        (
            ("gst", 4), ("cgst", 5), ("sgst", 5), ("igst", 5), ("itc", 4),
            ("17(5)", 6), ("blocked credit", 6), ("reverse charge", 6), ("rcm", 4),
            ("time of supply", 6), ("place of supply", 6), ("e-way", 4), ("customs", 4),
            ("input tax credit", 6), ("gst return", 5), ("gstr", 5),
        ),
    ),
    (
        "CA Final",
        "Direct & International Tax",
        (
            ("direct tax", 5), ("international tax", 6), ("transfer pricing", 6),
            ("dtaa", 6), ("115bac", 6), ("43b", 6), ("194j", 6), ("194c", 5),
            ("tds", 4), ("tcs", 3), ("income tax", 5), ("capital gain", 5),
            ("capital gains", 5), ("mat", 4), ("amt", 4), ("assessment", 3),
            ("nri taxation", 5), ("tax regime", 5),
        ),
    ),
    (
        "CA Final",
        "Audit & Assurance",
        (
            ("caro", 5), ("sa 230", 6), ("sa 600", 6), ("sa 700", 6), ("sa 315", 6),
            ("standards on auditing", 6), ("statutory audit", 5), ("group audit", 5),
            ("auditing", 4), ("audit", 3), ("peer review", 5), ("internal audit", 4),
            ("audit documentation", 5), ("auditor", 4),
        ),
    ),
    (
        "CA Final",
        "FR & Ind AS",
        (
            ("ind as", 5), ("financial reporting", 5), ("consolidation", 4),
            ("ifrs", 5), ("indas", 5), ("lease accounting", 5), ("revenue recognition", 5),
            ("goodwill", 3), ("financial instruments", 4), ("business combination", 5),
        ),
    ),
    (
        "CA Final",
        "AFM & Corporate Law",
        (
            ("afm", 4), ("sfm", 4), ("ibc", 5), ("insolvency", 5), ("sebi", 4),
            ("fema", 5), ("company law", 5), ("pmla", 5), ("corporate law", 5),
            ("forex", 4), ("merger", 3), ("fcra", 5),
        ),
    ),
    (
        "CA Final",
        "Amendments & Revision",
        (
            ("ca final", 6), ("cafinal", 6), ("icai", 5), ("castudents", 5),
            ("rtp", 4), ("mtp", 4), ("amendments", 4), ("amendment", 4),
            ("marathon", 3), ("ibs", 5),
        ),
    ),
    # ── CFA & Investing ────────────────────────────────────────────────────────
    (
        "CFA & Investing",
        "Equity & Valuation",
        (
            ("dcf", 5), ("discounted cash flow", 6), ("terminal value", 6),
            ("wacc", 6), ("valuation", 5), ("equity research", 6), ("cash flow", 4),
            ("intrinsic value", 6), ("ebitda", 5), ("enterprise value", 5),
            ("multiples", 4), ("free cash flow", 6), ("financial modeling", 5),
            ("deal advisory", 3), ("fp&a", 6),
        ),
    ),
    (
        "CFA & Investing",
        "Derivatives & Fixed Income",
        (
            ("derivatives", 5), ("put-call", 6), ("call option", 5), ("put option", 5),
            ("option greeks", 6), ("black-scholes", 6), ("delta", 3), ("futures", 4),
            ("bond", 3), ("duration", 3), ("convexity", 5), ("yield curve", 5),
            ("interest rate swap", 5), ("fixed income", 5),
        ),
    ),
    (
        "CFA & Investing",
        "Quant, Econ & Portfolio",
        (
            ("cfa", 5), ("portfolio management", 5), ("asset allocation", 5),
            ("sharpe", 5), ("capm", 5), ("standard deviation", 4), ("regression", 4),
            ("hypothesis", 4), ("macroeconomics", 4), ("ethics", 3), ("gips", 5),
        ),
    ),
    (
        "CFA & Investing",
        "Markets & Investing",
        (
            ("investing", 4), ("stock market", 5), ("nifty", 5), ("sensex", 5),
            ("mutual fund", 5), ("ipo", 4), ("dividend", 4), ("finance professional", 5),
            ("financial analysis", 4), ("personal finance", 5), ("wealth", 3),
        ),
    ),
    # ── Work & Client Ops ──────────────────────────────────────────────────────
    (
        "Work & Client Ops",
        "BUSY Formats & ERP",
        (
            ("busy", 4), (".fmt", 6), ("voucher", 4), ("bill format", 5),
            ("invoice format", 5), ("erp", 4), ("tally", 4), ("gstin", 4),
        ),
    ),
    (
        "Work & Client Ops",
        "Client Compliance & Filings",
        (
            ("client", 3), ("reconciliation", 4), ("ledger", 4), ("roc filing", 5),
            ("itr", 4), ("computation", 4), ("working papers", 4),
            ("articleship", 3),
        ),
    ),
    (
        "Work & Client Ops",
        "Excel & Productivity",
        (
            ("excel", 5), ("vba", 5), ("powerquery", 6), ("power query", 6),
            ("microsoft 365", 5), ("spreadsheet", 4), ("pivot table", 5),
            ("shortcut", 3), ("formula", 3), ("macro", 4),
        ),
    ),
    # ── Career & Resumes ───────────────────────────────────────────────────────
    (
        "Career & Resumes",
        "Resumes & CVs",
        (
            ("resume", 6), ("curriculum vitae", 6), ("bcg format", 5),
            ("cover letter", 5), ("articleship resume", 6),
        ),
    ),
    (
        "Career & Resumes",
        "Job Search & Interviews",
        (
            ("interview", 5), ("job search", 6), ("career", 4), ("toolkit", 3),
            ("whatnext", 5), ("recruiter", 5), ("hiring", 4), ("vacancy", 5),
            ("referral", 4), ("linkedin profile", 4),
        ),
    ),
    (
        "Career & Resumes",
        "Certificates & Marks",
        (
            ("marksheet", 6), ("certificate", 4), ("degree", 3), ("scorecard", 5),
            ("icai result", 5), ("pass certificate", 5),
        ),
    ),
    # ── Tech, AI & Dev ─────────────────────────────────────────────────────────
    (
        "Tech, AI & Dev",
        "AI & Prompting",
        (
            ("ai toolkit", 6), ("chatgpt", 6), ("openai", 5), ("claude", 5),
            ("gemini", 5), ("llm", 5), ("prompt", 4), ("copilot", 5),
            ("notebooklm", 6), ("perplexity", 5), ("ai", 3), ("artificial intelligence", 5),
        ),
    ),
    (
        "Tech, AI & Dev",
        "Software & Coding",
        (
            ("python", 5), ("javascript", 5), ("typescript", 5), ("react", 4),
            ("sql", 4), ("github", 5), ("git", 4), ("api", 3), ("powershell", 5),
            ("vscode", 5), ("script", 3), ("programming", 5), ("software", 3),
        ),
    ),
    (
        "Tech, AI & Dev",
        "Hardware & Laptops",
        (
            ("laptop", 5), ("expertbook", 6), ("asus", 4), ("intel core", 5),
            ("ssd", 4), ("gpu", 4), ("windows 11", 5), ("processor", 4),
            ("monitor", 3), ("keyboard", 3), ("smartphone", 4),
        ),
    ),
    # ── Lifestyle & Personal ───────────────────────────────────────────────────
    (
        "Lifestyle & Personal",
        "Travel & Bookings",
        (
            ("confirmation", 4), ("booking", 4), ("hotel", 5), ("flight", 5),
            ("resort", 5), ("itinerary", 5), ("visakhapatnam", 5), ("boarding pass", 6),
            ("check-in", 4), ("reservation", 4), ("ticket", 3),
        ),
    ),
    (
        "Lifestyle & Personal",
        "Food & Recipes",
        (
            ("recipe", 6), ("avocado", 5), ("toast", 4), ("ingredients", 5),
            ("cook", 3), ("cooking", 4), ("pasta", 4), ("restaurant", 4),
            ("breakfast", 4), ("protein", 3), ("calorie", 4),
        ),
    ),
    (
        "Lifestyle & Personal",
        "Shopping & Deals",
        (
            ("price in india", 6), ("buy", 3), ("amazon", 5), ("flipkart", 5),
            ("rs.", 3), ("discount", 4), ("wishlist", 4), ("unboxing", 4),
            ("carpet", 5), ("furniture", 4), ("decor", 4),
        ),
    ),
    (
        "Lifestyle & Personal",
        "Personal & Documents",
        (
            ("passport", 6), ("aadhaar", 6), ("pan card", 6), ("insurance", 4),
            ("medical", 4), ("bank statement", 5), ("driving licence", 5),
            ("healthier", 4), ("spirituality", 4), ("wellness", 4),
        ),
    ),
)

_LOGIN_NOISE_TITLES = {"instagram", "login • instagram", "linkedin", "youtube"}


def _boundary_score(haystack: str, phrase: str, weight: int) -> int:
    if " " in phrase or phrase.startswith(".") or "(" in phrase:
        return weight if phrase in haystack else 0
    if re.search(rf"(?<![a-z0-9]){re.escape(phrase.strip())}(?![a-z0-9])", haystack):
        return weight
    return 0


def classify_item(
    *,
    title: str = "",
    description: str = "",
    keywords: str = "",
    user_notes: str = "",
    content: str = "",
    path_str: str = "",
    url: str = "",
    platform: str = "",
    ext: str = "",
    is_link: bool = False,
) -> tuple[str, str]:
    """Return (primary_category, subcategory) using content, filename/title, path, and URL signals."""
    title_low = (title or "").lower()
    path_low = Path(path_str).as_posix().lower() if path_str else ""
    url_low = (url or "").lower()
    kw_low = (keywords or "").lower()
    notes_low = (user_notes or "").lower()
    desc_low = (description or "").lower()
    content_low = (content or "")[:4000].lower()

    # Weighted text buckets: title/keywords/notes carry higher authority than raw body text
    high_signal = f" {title_low} {kw_low} {notes_low} {path_low} "
    medium_signal = f" {desc_low} {urllib.parse.urlsplit(url_low).path} "
    low_signal = f" {content_low} "

    best_cat = ""
    best_sub = ""
    best_score = 0

    for cat, sub, rule_terms in _RULES:
        score = 0
        for term, weight in rule_terms:
            s_hi = _boundary_score(high_signal, term, weight * 2)
            s_med = _boundary_score(medium_signal, term, weight)
            s_lo = _boundary_score(low_signal, term, max(1, weight // 2))
            score += max(s_hi, s_med) + (s_lo if s_hi == 0 and s_med == 0 else 0)
        if score > best_score:
            best_score = score
            best_cat = cat
            best_sub = sub

    # Path context boosts for local documents when semantic text is thin or ambiguous
    if not is_link and path_low:
        if "/study/ca_final" in path_low or "/ca final" in path_low:
            if best_cat != "CA Final" or best_score < 6:
                return ("CA Final", best_sub if best_cat == "CA Final" else "Study Materials")
        if "/study/cfa" in path_low or "/cfa" in path_low:
            if best_cat != "CFA & Investing" or best_score < 6:
                return ("CFA & Investing", best_sub if best_cat == "CFA & Investing" else "CFA Prep")
        if "/work/busy" in path_low or "busy_directory" in path_low or ext.lower() == ".fmt":
            return ("Work & Client Ops", "BUSY Formats & ERP")
        if "/work/clients" in path_low or "/work/" in path_low:
            if best_score < 6:
                return ("Work & Client Ops", "Client Compliance & Filings")
        if "/personal" in path_low and best_score < 5:
            return ("Lifestyle & Personal", "Personal & Documents")

    if best_score >= 5 and best_cat and best_sub:
        return best_cat, best_sub

    # Clean, explicit fallbacks so every saved link & file lands in a helpful bucket
    if is_link:
        plat = (platform or "Web").strip()
        if plat == "Instagram":
            is_untagged = (
                title_low.strip() in _LOGIN_NOISE_TITLES
                or "required login" in desc_low
                or "bare stub" in desc_low
                or "link saved —" in desc_low
            ) and not notes_low.strip()
            return ("Saved Media", "Instagram Reels (Untagged)" if is_untagged else "Instagram Reels")
        if plat == "YouTube":
            return ("Saved Media", "YouTube Videos & Shorts")
        if plat == "LinkedIn":
            return ("Saved Media", "LinkedIn Posts")
        return ("Saved Media", "Web Bookmarks")

    if "recalldesk mobile notes" in path_low:
        return ("Saved Media", "Quick Mobile Notes")

    ext_low = (ext or Path(path_str).suffix).lower()
    if ext_low == ".pdf":
        return ("General Documents", "PDF Documents")
    if ext_low in {".xlsx", ".xlsm", ".csv"}:
        return ("General Documents", "Spreadsheets")
    if ext_low in {".docx", ".pptx", ".epub"}:
        return ("General Documents", "Word & Presentations")
    return ("General Documents", "Notes & Files")


def get_all_categories() -> list[str]:
    return list(CATEGORY_TAXONOMY.keys())


def get_subcategories_for(category: str) -> list[str]:
    if not category or category == "All":
        seen: list[str] = []
        for subs in CATEGORY_TAXONOMY.values():
            for s in subs:
                if s not in seen:
                    seen.append(s)
        return seen
    return list(CATEGORY_TAXONOMY.get(category, ()))
