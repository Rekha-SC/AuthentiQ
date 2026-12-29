"""
components.py — the AuthentiQ design's building blocks as HTML (styled by theme.css).

Streamlit draws its own widgets (inputs, buttons, file upload); everything that only SHOWS
information (cards, banners, tables, the progress steps) is drawn here as HTML, so it can look
exactly like the design.

SAFETY: every value that came from the server or from a user goes through escape() before it
is put into HTML. A candidate ID, an employer name or a letter value can never inject code
(cross-site scripting); check_portal.py proves it.
"""
import base64
from functools import lru_cache
from html import escape
from pathlib import Path

from portal.presentation import (consent_rows, ist, match_summary, signature_text, split_report,
                                 verdict_heading)

ASSETS = Path(__file__).parent
TONE_PILL = {"good": "aq-good", "bad": "aq-bad", "warn": "aq-warn", "info": "aq-info", "muted": "aq-muted-pill",
             "gold": "aq-gold-pill"}
TONE_ICON = {"good": ("✓", "#E7F4EC", "#136C3A"), "bad": ("!", "#FDF0EE", "#B42318"),
             "warn": ("!", "#F7EFD6", "#8A6C0E"), "info": ("i", "#E3F2F0", "#0E6E6A")}


# Simple line icons (stroke SVG), as in the design; drawn in the current text colour.
ICON_PATHS = {
    "database": '<ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3"/>',
    "phone": '<rect x="6" y="2" width="12" height="20" rx="2"/><path d="M10 18h4"/>',
    "shield": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/>',
    "shield_check": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
}


def icon(name: str, size: int = 18) -> str:
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex:none">{ICON_PATHS[name]}</svg>')


@lru_cache(maxsize=1)
def theme_css() -> str:
    return (ASSETS / "theme.css").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def logo_data_uri() -> str:
    """The logo, inlined, so it shows without serving files (and works offline)."""
    return "data:image/png;base64," + base64.b64encode((ASSETS / "assets" / "authentiq_logo.png").read_bytes()).decode()


def pill(text: str, tone: str) -> str:
    return f'<span class="aq-pill {TONE_PILL.get(tone, "aq-muted-pill")}">{escape(text)}</span>'


def wordmark() -> str:
    return '<span class="aq-wordmark">Authenti<span>Q</span></span>'


def sidebar_brand() -> str:
    return f'<div class="aq-brand"><img src="{logo_data_uri()}" alt="AuthentiQ logo">{wordmark()}</div>'


def account_card(user: dict) -> str:
    initials = user["company_code"][:2].upper()              # Veloxa Technologies (VLX) -> VL
    return (f'<div class="aq-account"><div class="aq-avatar">{escape(initials)}</div><div>'
            f'<b>{escape(user["company_name"])}</b><small>{escape(user["email"])}</small></div></div>')


def top_line(trail: str) -> str:
    return (f'<div class="aq-topline"><span>{trail}</span>'
            f'<span><span class="aq-dot"></span>Session secure · ends after 30 idle minutes</span></div>')


def page_header(title: str, subtitle: str, trail: str | None = None) -> str:
    return (top_line(trail or f"<b>{escape(title)}</b>")
            + f'<h1 class="aq-title">{escape(title)}</h1><p class="aq-sub">{escape(subtitle)}</p>')


def stat_cards(stats: list[tuple[str, str, str, str]]) -> str:
    """[(label, value, tone, note)] -> a row of number cards."""
    cards = "".join(f'<div class="aq-stat"><div class="label">{escape(label)}</div>'
                    f'<div class="value tone-{tone}">{escape(str(value))}</div><div class="note">{escape(note)}</div></div>'
                    for label, value, tone, note in stats)
    return f'<div class="aq-stats">{cards}</div>'


def progress_steps(steps: list[tuple[str, str, str]]) -> str:
    marks = {"done": "✓", "bad": "!", "todo": "·"}
    items = "".join(f'<li><span class="aq-step-mark aq-step-{state}">{marks[state]}</span><div>'
                    f'<b class="{"tone-bad" if state == "bad" else ""}">{escape(label)}</b>'
                    f'<span class="when">{escape(detail)}</span></div></li>' for label, detail, state in steps)
    return f'<ol class="aq-steps" aria-label="Check progress">{items}</ol>'


def verdict_hero(report: dict) -> str:
    tone, headline, explanation = verdict_heading(report)
    icon, background, colour = TONE_ICON.get(tone, TONE_ICON["info"])
    side = ""
    matching, checked = match_summary(report)
    if checked:
        badges = pill(f"Issuer trust {report['issuer_trust_level']}", "gold") if report["issuer_trust_level"] else ""
        signatures = signature_text(report)
        badges += " " + pill(signatures, "good" if signatures and "INVALID" not in signatures else "bad") if signatures else ""
        side = (f'<div class="aq-hero-side"><div style="display:flex;justify-content:space-between;font-size:14px">'
                f'<b>{matching} of {checked} fields match</b><span class="tone-muted">{round(100 * matching / checked)}%</span></div>'
                f'<div class="aq-bar"><div style="width:{100 * matching / checked:.1f}%"></div></div>{badges}</div>')
    return (f'<section class="aq-card aq-hero"><div class="aq-hero-main">'
            f'<div class="aq-hero-icon" style="background:{background};color:{colour}">{icon}</div>'
            f'<div><h2 style="color:{colour}">{escape(headline)}</h2><p>{escape(explanation)}</p></div></div>{side}</section>')


def field_table(report: dict) -> str:
    rows = ""
    for row in report["field_results"]:
        is_mismatch = row["result"] == "mismatch"
        result = pill("Does not match", "bad") if is_mismatch else '<span class="tone-good"><b>✓ Matches</b></span>'
        rows += (f'<tr class="{"aq-row-bad" if is_mismatch else ""}"><th scope="row">{escape(row["label"])}</th>'
                 f'<td>{escape(row["letter_value"])}</td><td class="right">{result}</td></tr>')
    return (f'<div class="aq-table-box"><div style="padding:16px 18px 8px"><p class="aq-h2">Field by field</p>'
            f'<span class="aq-muted">Values as printed on the letter</span></div><table class="aq-table"><thead><tr>'
            f'<th scope="col" style="width:32%">Field</th><th scope="col" style="width:42%">On the letter</th>'
            f'<th scope="col" class="right" style="width:26%">Result</th></tr></thead><tbody>{rows}</tbody></table>'
            f'<p class="aq-muted" style="padding:12px 18px;margin:0;border-top:1px solid #EFEBE3">AuthentiQ never holds the '
            f"employer's values: it proves only whether each value on the letter matches the signed record.</p></div>")


def heatmap_legend(caption: str) -> str:
    return (f'<div class="aq-legend"><span>Low</span><div></div><span>High</span></div>'
            f'<p class="aq-muted" style="margin:0">{escape(caption)}</p>')


def hr_report_card(hr_report: dict, source_caption: str) -> str:
    summary, steps = split_report(hr_report["text"])
    cards = "".join(f'<div><b>STEP {number}</b>{escape(step)}</div>' for number, step in enumerate(steps, start=1))
    next_steps = f'<div class="aq-next">{cards}</div>' if cards else ""
    return (f'<section class="aq-card"><div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap">'
            f'<p class="aq-h2">Report for HR</p>{pill(source_caption, "info" if hr_report["source"] == "llm" else "muted")}</div>'
            f'<p style="margin:10px 0 0;font-size:15px;line-height:1.6;color:#2A3345">{escape(summary)}</p>'
            f'{next_steps}</section>')


def consents_table(consents: list[dict]) -> str:
    rows = "".join(
        f'<tr><th scope="row" class="mono">{escape(row["consent_id"])}</th><td>{escape(row["authentiq_id"])}</td>'
        f'<td>{escape(row["hiring_reference"])}</td><td>{pill(*row["status"])}</td><td class="tone-muted">{escape(row["requested"])}</td>'
        f'<td class="tone-muted">{escape(row["answer_by"]) or "—"}</td></tr>' for row in consent_rows(consents))
    return (f'<div class="aq-table-box"><table class="aq-table" style="min-width:760px"><thead><tr>'
            f'<th scope="col">Consent</th><th scope="col">Candidate</th><th scope="col">Hiring ref</th>'
            f'<th scope="col">Status</th><th scope="col">Requested (IST)</th><th scope="col">Answer by</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def scans_table(scans: list[dict], verdict_tones: dict) -> str:
    rows = ""
    for scan in scans:
        tone, label = verdict_tones.get(scan["verdict"], ("muted", scan["verdict"]))
        fields = (f'<b class="tone-bad">{escape(", ".join(scan["mismatched_fields"]))}</b>' if scan["mismatched_fields"]
                  else '<span class="tone-muted">—</span>')
        issuer = f'{escape(scan["issuer"])} · {escape(scan["issuer_trust_level"] or "-")}' if scan["issuer"] else "—"
        rows += (f'<tr><th scope="row" class="mono">{escape(scan["scan_id"])}</th><td class="tone-muted">{escape(ist(scan["checked_at"]))}</td>'
                 f'<td>{escape(scan["authentiq_id"])}</td><td>{issuer}</td><td>{pill(label, tone)}</td><td>{fields}</td>'
                 f'<td class="right tone-muted">{scan["duration_ms"]} ms</td></tr>')
    return (f'<div class="aq-table-box"><table class="aq-table" style="min-width:900px"><thead><tr>'
            f'<th scope="col">Scan</th><th scope="col">When (IST)</th><th scope="col">Candidate</th><th scope="col">Issuer · trust</th>'
            f'<th scope="col">Verdict</th><th scope="col">Fields not matching</th><th scope="col" class="right">Time</th>'
            f'</tr></thead><tbody>{rows}</tbody></table></div>')


def note(text: str) -> str:
    return f'<div class="aq-note">{icon("shield")}<span>{escape(text)}</span></div>'


def footer() -> str:
    return ('<div class="aq-footer"><span>Employee data never leaves the employer. AuthentiQ keeps only consents '
            'and scan logs · DPDP Act 2023</span><span>AuthentiQ POC v1.0</span></div>')


def login_panel() -> str:
    promises = [("database", "Records stay with the employer", "You get match or no match per field, never the record."),
                ("phone", "The candidate consents by OTP", "No check runs without their approval."),
                ("shield_check", "Signed to last", "Classical and post-quantum signatures on every record.")]
    items = "".join(f'<div class="aq-promise"><div class="icon">{icon(name, 20)}</div><div><b>{title}</b><span>{text}</span></div></div>'
                    for name, title, text in promises)
    return (f'<div class="aq-login"><div class="aq-brand" style="margin:0"><img src="{logo_data_uri()}" alt="AuthentiQ logo" '
            f'style="width:52px;height:52px">{wordmark()}</div><h1>Verify employment in seconds. The data never moves.</h1>'
            f'<p class="lead">Check a candidate\'s relieving letter, experience letter or payslip field by field, '
            f'against the record their old employer signed.</p>{items}</div>')


def sms_inbox(messages: list[dict]) -> str:
    """The demo phone: SMS bubbles, wrapped (no sideways scrolling), with the code shown large."""
    if not messages:
        bubbles = '<p class="aq-sms-empty">No messages yet. Ask for a code on the left.</p>'
    else:
        bubbles = "".join(
            f'<div class="aq-sms"><div class="meta">To {escape(message["to"])} · {escape(message["sent"])}</div>'
            f'<div class="bubble">{escape(message["text"])}</div>'
            + (f'<div class="code" aria-label="Code">{escape(message["code"])}</div>' if message["code"] else "")
            + "</div>" for message in messages)
    return (f'<div class="aq-inbox"><div class="aq-inbox-head">{icon("phone", 14)} Demo only · the candidate\'s phone</div>'
            f'{bubbles}</div>')


def phone_header() -> str:
    return (f'<div class="aq-phone-head"><img src="{logo_data_uri()}" alt="AuthentiQ logo">{wordmark()}'
            f'<span class="secure">{icon("lock", 13)} Secure</span></div>')


def consent_request_card(details: dict) -> str:
    chips = "".join(f"<span>{escape(field)}</span>" for field in details["fields_requested"])
    answer_by = f'<div><dt>Answer by</dt><dd class="tone-warn">{escape(ist(details["respond_by"]))} IST</dd></div>' \
        if details["status"] == "pending" else ""
    return (f'<div class="aq-eyebrow">Employment check request</div>'
            f'<h1 class="aq-title" style="font-size:27px;margin-top:6px">{escape(details["requesting_employer"])} wants to '
            f'check your employment record</h1><dl class="aq-dl">'
            f'<div><dt>Record from</dt><dd>{escape(details["issuer"])} · {escape(details["authentiq_id"])}</dd></div>'
            f'<div><dt>Purpose</dt><dd>{escape(details["purpose"])}</dd></div>{answer_by}</dl>'
            f'<b style="font-size:13px">They will check these fields</b><div class="aq-chips">{chips}</div>'
            + note(f'{details["requesting_employer"]} sees only match or no match for each field. '
                   f'Your record stays with {details["issuer"]}.'))
