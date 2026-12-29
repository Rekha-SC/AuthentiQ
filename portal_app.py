"""
portal_app.py — STEP 9 (redesigned): the AuthentiQ portal, for HR and for the candidate.

Run after Step 8, in TWO terminals:
    python run_platform.py                 terminal 1: employer APIs + gateway + BFF
    streamlit run portal_app.py            terminal 2: opens http://localhost:8501

Screens (the design canvas "AuthentiQ portal theme"):
    HR · Sign in            split screen: what AuthentiQ promises, and the sign-in form
    HR · Consent requests   ask a candidate for consent; status counts; the request table
    HR · Verify a letter    the form, then the result: progress, verdict, field table, heatmap, HR report
    HR · Scan history       every check this employer ran, with search, filter and CSV export
    Candidate               the consent page the SMS link opens (?consent=CN-...), phone-width

Three files, three jobs:
    portal_app.py            WHICH screen, and Streamlit's widgets (inputs, buttons, uploads)
    portal/components.py     the design's HTML pieces (cards, tables, banners), every value escaped
    portal/presentation.py   the rules: colours, labels, IST times, counts (tested without a browser)

How Streamlit works: the WHOLE script runs again, top to bottom, on every
click. What must survive a click is kept in st.session_state, which is private to one browser tab.
Buttons use on_click callbacks, which run BEFORE the rerun, so the next run already shows the new screen.
"""
import base64
from pathlib import Path

import streamlit as st

from authentiq.notifications import read_outbox
from portal import components as ui
from portal.bff_client import BffClient, PortalError
from portal.presentation import (VERDICT_DISPLAY, approved_consents, check_progress, consent_counts,
                                 demo_phone_messages, forensics_caption, report_download_text, report_source_caption,
                                 scan_rows, scan_stats, scans_csv)

LOGO_FILE = Path(__file__).parent / "portal" / "assets" / "authentiq_logo.png"
HR_PAGES = {"consents": "Consent requests", "verify": "Verify a letter", "history": "Scan history"}
CONSENT_FILTERS = {"All": None, "Waiting": "pending", "Approved": "approved", "Verified": "used"}

st.set_page_config(page_title="AuthentiQ", page_icon=str(LOGO_FILE), layout="wide")
st.markdown(f"<style>{ui.theme_css()}</style>", unsafe_allow_html=True)
if "bff_client" not in st.session_state:          # one client (and one session cookie) per browser tab
    st.session_state.bff_client = BffClient()
client: BffClient = st.session_state.bff_client
if st.query_params.get("consent"):                # opened from the candidate's SMS link
    st.session_state.view = "candidate"


def html(markup: str) -> None:
    """Show design HTML. Only components.py's output goes here: it escapes every value."""
    st.markdown(markup, unsafe_allow_html=True)


def attempt(action, *arguments):
    """Run one BFF call. Shows the error and returns None if it is refused.
    If the call ENDED a logged-in session (idle timeout, logout elsewhere), go back to the login screen."""
    was_logged_in = client.is_logged_in
    try:
        return action(*arguments)
    except PortalError as problem:
        if was_logged_in and not client.is_logged_in:
            st.session_state.notice = problem.message        # shown on the login screen after the rerun
            st.rerun()
        st.error(problem.message)
        return None


def flash(message: str) -> None:
    """A success message that survives one rerun (shown at the top of the next screen)."""
    st.session_state.flash = message


def show_flash() -> None:
    if st.session_state.get("flash"):
        st.success(st.session_state.pop("flash"))


# ---------------- on_click callbacks: they change state; Streamlit then reruns the script ----------------
def set_view(view: str) -> None:
    st.session_state.view = view


def start_new_check() -> None:
    for key in ("last_report", "last_consent"):
        st.session_state.pop(key, None)


def log_out() -> None:
    try:
        client.logout()
    except PortalError:
        pass                                   # the session had already ended: logged out either way
    start_new_check()
    st.session_state.view = "consents"


def leave_candidate_page() -> None:
    st.query_params.clear()
    st.session_state.view = "consents"


# ---------------------------------------------------------------------------
# HR · Sign in
# ---------------------------------------------------------------------------
def login_page():
    promises, form_side = st.columns([1.15, 1], gap="large")
    with promises:
        html(ui.login_panel())
    with form_side:
        html('<div style="height:48px"></div><h2 class="aq-title" style="font-size:34px">Sign in</h2>'
             '<p class="aq-sub">For HR teams of registered employers.</p>')
        if st.session_state.get("notice"):
            st.warning(st.session_state.pop("notice"))
        with st.form("login"):
            email = st.text_input("Work email", placeholder="hr@vlx.example.com")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", type="primary")
        if submitted and attempt(client.login, email, password):
            st.rerun()
        html(ui.note("After 5 wrong passwords the account locks for 15 minutes. "
                     "Sessions end after 30 idle minutes."))
        st.caption("Demo logins: data/authentiq_secrets/demo_hr_accounts.json")
        st.button("Candidate? Open the consent page (demo) →", on_click=set_view, args=("candidate",))


# ---------------------------------------------------------------------------
# HR · sidebar (shared by the three HR pages)
# ---------------------------------------------------------------------------
def sidebar(view: str, waiting_count: int):
    with st.sidebar:
        html(ui.sidebar_brand())
        html('<p class="aq-nav-label">Workspace</p>')
        for page_key, label in HR_PAGES.items():
            if page_key == "consents" and waiting_count:
                label = f"{label}  ·  {waiting_count} waiting"
            st.button(label, key=f"nav_{page_key}", type="primary" if view == page_key else "secondary",
                      on_click=set_view, args=(page_key,))
        html(ui.account_card(client.user))
        st.button("Log out", key="log_out", on_click=log_out)
        st.button("Open candidate page (demo) →", key="to_candidate", on_click=set_view, args=("candidate",))


# ---------------------------------------------------------------------------
# HR · Consent requests
# ---------------------------------------------------------------------------
def consents_page(consents: list[dict]):
    html(ui.page_header("Consent requests",
                        "A check can run only after the candidate approves it with an OTP sent to their own phone."))
    show_flash()
    counts = consent_counts(consents)
    html(ui.stat_cards([("Waiting for candidate", counts["waiting"], "warn", "72 hours to answer"),
                        ("Approved, ready to verify", counts["approved"], "info", "Valid for 30 days"),
                        ("Verified", counts["verified"], "good", "Each consent is used once"),
                        ("Declined or expired", counts["closed"], "muted", "Contacts erased")]))

    html('<p class="aq-h2">Ask a candidate for consent</p><p class="aq-muted">They get an SMS and an email link, '
         'and have 72 hours to answer. Reminders go out after 24 and 48 hours.</p>')
    with st.form("request_consent", clear_on_submit=True):
        id_column, reference_column = st.columns(2)
        authentiq_id = id_column.text_input("Candidate's AuthentiQ ID", placeholder="AQ-ORB-2026-JVZHWJR6")
        hiring_reference = reference_column.text_input("Your hiring reference", placeholder="OFFER-004")
        phone_column, email_column = st.columns(2)
        phone = phone_column.text_input("Candidate's mobile", placeholder="+916680319147")
        email = email_column.text_input("Candidate's email", placeholder="name@example.com")
        st.caption("The mobile and email are erased when the request closes.")
        submitted = st.form_submit_button("Send consent request", type="primary")
    if submitted:
        created = attempt(client.request_consent, authentiq_id, hiring_reference, phone, email)
        if created:
            flash(f"Request {created['consent_id']} sent. The candidate has 72 hours to approve it by OTP.")
            st.rerun()                         # reload the list, so the new request shows straight away

    title_column, filter_column = st.columns([1, 1])
    title_column.markdown('<p class="aq-h2" style="margin-top:18px">Your requests</p>', unsafe_allow_html=True)
    chosen_filter = filter_column.radio("Filter by status", list(CONSENT_FILTERS), horizontal=True,
                                        label_visibility="collapsed")
    shown = [consent for consent in consents
             if CONSENT_FILTERS[chosen_filter] in (None, consent["status"])]
    if shown:
        html(ui.consents_table(shown))
    else:
        st.info("No requests here yet.")
    if counts["approved"]:
        st.button(f"Verify an approved consent ({counts['approved']}) →", type="primary",
                  on_click=set_view, args=("verify",))


# ---------------------------------------------------------------------------
# HR · Verify a letter (form, then result)
# ---------------------------------------------------------------------------
def verify_page(consents: list[dict]):
    if st.session_state.get("last_report"):
        result_page(st.session_state.last_report, st.session_state.get("last_consent"))
        return
    html(ui.page_header("Verify a letter",
                        "Field-by-field check against the record the old employer signed at relieving."))
    choices = approved_consents(consents)
    if not choices:
        st.info("No approved consent yet. A check can run only after the candidate approves by OTP.")
        st.button("Go to consent requests", on_click=set_view, args=("consents",))
        return
    with st.form("verify"):
        consent_id = st.selectbox("Approved consent", list(choices), format_func=choices.get)
        pan_column, letter_column = st.columns([1, 2])
        candidate_pan = pan_column.text_input("Candidate's PAN (binds the letter to the person)", max_chars=10)
        letter = letter_column.file_uploader("Letter the candidate submitted (PDF)", type=["pdf"])
        submitted = st.form_submit_button("Verify", type="primary")
    if submitted:
        if letter is None:
            st.error("Please upload the letter.")
            return
        report = attempt(client.verify, consent_id, candidate_pan, letter.name, letter.getvalue())
        if report:
            st.session_state.last_report = report
            st.session_state.last_consent = attempt(client.consent_status, consent_id)
            st.rerun()


def result_page(report: dict, consent: dict | None):
    reference = f" · hiring ref {consent['hiring_reference']}" if consent else ""
    html(ui.page_header("Verification result", f"{report['authentiq_id']}{reference} · scan {report['scan_id'] or '-'}",
                        trail="Verify a letter / <b>Result</b>"))
    download_column, new_column, _ = st.columns([1, 1, 4])
    download_column.download_button("Download report", report_download_text(report, client.user["company_name"]),
                                    file_name=f"AuthentiQ-{report['scan_id'] or 'check'}.txt", mime="text/plain")
    new_column.button("New check", type="primary", on_click=start_new_check)
    html(ui.progress_steps(check_progress(consent, report)))
    html(ui.verdict_hero(report))
    if report["field_results"] and report.get("forensics"):
        table_column, heatmap_column = st.columns([3, 2], gap="medium")
        with table_column:
            html(ui.field_table(report))
        with heatmap_column, st.container(border=True):
            html('<p class="aq-h2">Where it was edited</p>')
            st.image(base64.b64decode(report["forensics"]["overlay_jpeg_base64"]))
            html(ui.heatmap_legend(forensics_caption(report["forensics"])))
    elif report["field_results"]:
        html(ui.field_table(report))
    if report.get("hr_report"):
        html(ui.hr_report_card(report["hr_report"], report_source_caption(report["hr_report"])))


# ---------------------------------------------------------------------------
# HR · Scan history
# ---------------------------------------------------------------------------
def history_page():
    scans = attempt(client.list_scans) or []
    html(ui.page_header("Scan history", f"Every check {client.user['company_name']} has run. "
                                        "The candidate sees the same entries in their own history."))
    stats = scan_stats(scans)
    html(ui.stat_cards([
        ("Checks run", stats["checks"], "navy", "All time"),
        ("Verified", stats["verified"], "good", f"{stats['verified_share']}% of checks"),
        ("Mismatch", stats["mismatch"], "bad",
         f"Most common: {stats['most_common_mismatch']}" if stats["most_common_mismatch"] else "None yet"),
        ("Median check time", f"{stats['median_ms']} ms" if stats["median_ms"] is not None else "—", "info",
         "Target under 1 second")]))
    search_column, filter_column, export_column = st.columns([2, 2, 1])
    search = search_column.text_input("Search", placeholder="Search AuthentiQ ID or scan ID", label_visibility="collapsed")
    verdict_filter = filter_column.radio("Filter by verdict", ["All", "Verified", "Mismatch", "Other"], horizontal=True,
                                         label_visibility="collapsed")
    shown = scan_rows(scans, search, verdict_filter)
    export_column.download_button("Export CSV", scans_csv(shown), file_name="authentiq-scan-history.csv",
                                  mime="text/csv")
    if shown:
        html(ui.scans_table(shown, VERDICT_DISPLAY))
        st.caption(f"Showing {len(shown)} of {len(scans)} checks")
    else:
        st.info("No checks yet." if not scans else "No checks match this search.")
    html(ui.note("The scan log keeps only the names of fields that did not match, never the values on the letter. "
                 "To see a letter's values again, run a new check with a new consent."))


# ---------------------------------------------------------------------------
# Candidate · consent page (phone-width)
# ---------------------------------------------------------------------------
def candidate_page():
    html("<style>.block-container{max-width:1000px}</style>")
    phone, inbox = st.columns([1.15, 1], gap="large")       # side by side on a laptop; stacked on a phone
    with phone:
        html(ui.phone_header())
        consent_id = st.text_input("Consent ID from the SMS link", value=st.query_params.get("consent", ""),
                                   placeholder="CN-1A2B3C4D5E6F").strip()
        if consent_id:
            request_details = attempt(client.consent_request, consent_id)
            if request_details:
                candidate_decision(request_details)
    with inbox:
        html(ui.sms_inbox(demo_phone_messages(read_outbox())))
        st.button("Refresh inbox", key="refresh_inbox")       # any click reruns the page, which rereads the inbox
    st.button("← Back to the HR portal (demo)", on_click=leave_candidate_page)


def candidate_decision(request_details: dict):
    html(ui.consent_request_card(request_details))
    if request_details["status"] != "pending":
        st.info(f"This request is {request_details['status']}. Nothing more to do.")
        return
    consent_id = request_details["consent_id"]
    with st.container(border=True):
        html('<p class="aq-h2">Confirm it\'s you</p><p class="aq-muted">We send a 6-digit code to the mobile number '
             'the employer gave. It is valid for 10 minutes; you can ask for at most 3 codes.</p>')
        if st.button("Send me a code", key="send_code"):
            sent = attempt(client.send_otp, consent_id)
            if sent:
                st.success(sent["message"])
        with st.form("approve", border=False):
            otp = st.text_input("6-digit code", max_chars=6, placeholder="······")
            approved = st.form_submit_button("Approve check", type="primary")
        if approved and attempt(client.approve, consent_id, otp):
            st.rerun()
    if st.button("Decline this request", key="decline") and attempt(client.decline, consent_id):
        st.rerun()


# ---------------------------------------------------------------------------
view = st.session_state.get("view", "consents")
if view == "candidate":
    candidate_page()
elif not client.is_logged_in:
    login_page()
else:
    view = view if view in HR_PAGES else "consents"
    hr_consents = attempt(client.list_consents) or []                  # loaded once per run, used by two pages
    sidebar(view, consent_counts(hr_consents)["waiting"])
    if view == "consents":
        consents_page(hr_consents)
    elif view == "verify":
        verify_page(hr_consents)
    else:
        history_page()
html(ui.footer())
