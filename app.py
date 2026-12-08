"""Streamlit front end for rag-healthcare-qa.

Run locally:  streamlit run app.py
Deployed:     set DATABASE_URL and GEMINI_API_KEY in the host's secrets settings.
"""

import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import streamlit as st
from pgvector.psycopg import register_vector

st.set_page_config(page_title="ABDM and FHIR document Q&A", layout="centered")


def _load_secrets_into_env():
    """On a host, secrets come from st.secrets; locally, ask.py reads .env instead."""
    try:
        for key in ("DATABASE_URL", "GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FALLBACK_MODEL"):
            if key in st.secrets and not os.environ.get(key):
                os.environ[key] = str(st.secrets[key])
    except Exception:
        pass  # no secrets file locally


_load_secrets_into_env()

import ask  # noqa: E402  (needs the environment variables set above)
from examples import EXAMPLES  # noqa: E402

# Limits that protect the free-tier quota of a public demo.
SESSION_CAP = int(os.environ.get("APP_SESSION_CAP", "10"))
DAILY_CAP = int(os.environ.get("APP_DAILY_CAP", "200"))
MAX_QUESTION_CHARS = 300

REPO_URL = "https://github.com/sudhirmadaan/rag-healthcare-qa"
REFUSAL = "I can't find that in the documents."
SAVED_PATH = Path(__file__).parent / "saved_answers" / "examples.json"


def normalize(question: str) -> str:
    return " ".join(question.lower().split())


@st.cache_data
def load_saved() -> dict:
    """Answers saved earlier by make_cache.py, keyed by normalized question."""
    try:
        data = json.loads(SAVED_PATH.read_text(encoding="utf-8"))
        return {normalize(item["question"]): item["result"] for item in data["answers"]}
    except Exception:
        return {}


@st.cache_resource(show_spinner="Loading the embedding model (first visit only)...")
def warm_embedder():
    ask.get_embedder()
    return True


@st.cache_resource
def _usage():
    return {"day": None, "count": 0, "lock": threading.Lock()}


def take_daily_slot() -> bool:
    """Count questions per day across all visitors. Resets when the app restarts."""
    usage = _usage()
    today = time.strftime("%Y-%m-%d")
    with usage["lock"]:
        if usage["day"] != today:
            usage["day"], usage["count"] = today, 0
        if usage["count"] >= DAILY_CAP:
            return False
        usage["count"] += 1
        return True


def run_question(question: str) -> dict:
    # A fresh connection per question avoids stale connections on a long-running host.
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        register_vector(conn)
        return ask.ask(conn, question)


def redact(text: str) -> str:
    """Remove secrets from an error message before it is shown or logged."""
    for key in ("DATABASE_URL", "GEMINI_API_KEY"):
        value = os.environ.get(key)
        if value:
            text = text.replace(value, "[redacted]")
    try:
        password = urlparse(os.environ.get("DATABASE_URL", "")).password
        if password:
            text = text.replace(password, "[redacted]")
    except Exception:
        pass
    text = re.sub(r"(postgres(?:ql)?://[^:\s/]+:)[^@\s]+@", r"\1[redacted]@", text)
    text = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[redacted]", text)
    return text


def describe_error(exc: Exception) -> tuple[str, str]:
    """Return (kind, message for the visitor)."""
    text = str(exc)
    if isinstance(exc, RuntimeError) and "All models failed" in text:
        return "busy", (
            "The language model service is busy or unavailable right now (this demo uses a "
            "free tier). Try again in a minute, or switch on saved answers in the sidebar."
        )
    if isinstance(exc, psycopg.OperationalError):
        return "database_connection", (
            "The app could not connect to the database. This is a problem on the demo's "
            "side, not with your question."
        )
    if isinstance(exc, psycopg.Error):
        return "database_query", (
            "The database rejected the search (a permissions or setup problem on the "
            "demo's side)."
        )
    if isinstance(exc, KeyError):
        return "configuration", "A required setting is missing from the demo's configuration."
    return "unexpected", "Something unexpected went wrong while answering."


def with_note(saved: dict, note: str) -> dict:
    result = dict(saved)
    result["_note"] = note
    return result


def cited_numbers(answer: str) -> set[int]:
    return {int(n) for n in re.findall(r"\[(\d+)\]", answer)}


def render(result: dict):
    if result.get("_note"):
        st.info(f"{result['_note']} Saved answer generated {result.get('ts', 'earlier')}.")

    answer = result["answer"].strip()
    refused = answer.startswith(REFUSAL)
    if refused:
        st.info(f"{answer} The documents loaded in this demo do not answer that question.")
        # The search always returns the nearest passages, however far away, so show them
        # as what they are: the closest matches, none of which were used.
        with st.expander("Closest passages the search found (none were relevant)"):
            st.caption(
                "The search always returns the nearest passages, however far away. "
                "None of these answered the question, so the answer did not use them. "
                "Smaller distance means closer."
            )
            for i, chunk in enumerate(result["chunks"], start=1):
                st.markdown(
                    f"**[{i}] {chunk['source']}, p.{chunk['page']}** (distance {chunk['distance']:.3f})"
                )
                snippet = chunk["content"]
                st.text(snippet[:400] + ("..." if len(snippet) > 400 else ""))
    else:
        st.markdown(answer)
        cited = cited_numbers(answer)
        st.subheader("Sources")
        st.caption("The passages the answer was based on, closest first. Smaller distance means closer.")
        for i, chunk in enumerate(result["chunks"], start=1):
            tag = "cited" if i in cited else "retrieved, not cited"
            label = f"[{i}] {chunk['source']}, p.{chunk['page']}  ({tag}, distance {chunk['distance']:.3f})"
            with st.expander(label):
                st.text(chunk["content"])

    with st.expander("Run details"):
        st.write(f"Model: {result['model']} (attempts: {result['attempts']})")
        st.write(
            f"Time: embed {result['embed_s']}s, database {result['db_s']}s, "
            f"generate {result['generate_s']}s"
        )
        st.write(
            f"Tokens: {result['tokens_in']} in, {result['tokens_out']} out. "
            f"Estimated cost at paid list prices: ${result['notional_cost_usd']:.6f} "
            "(this demo runs on a free tier)."
        )


def set_example(text: str):
    st.session_state.question = text
    st.session_state.run_now = True


SAVED = load_saved()

with st.sidebar:
    st.header("About")
    st.write(
        "A retrieval-augmented Q&A demo over public ABDM and FHIR documentation. "
        "Every answer cites its source passages, and the system says so when the "
        "documents do not contain the answer."
    )
    st.write(
        "Evaluated on a 12-question set: 11 of 12 pass. The README explains the "
        "method and the one known failure."
    )
    st.markdown(f"[Source code and write-up]({REPO_URL})")
    st.divider()
    use_saved = st.toggle(
        "Use saved answers (no live model call)",
        value=False,
        disabled=not SAVED,
        help="Shows answers saved earlier for the four example questions.",
    )
    if not SAVED:
        st.caption("No saved answers are available in this deployment.")
    st.caption(
        "The documents were collected online, may be out of date, and are not official "
        "copies. This is a technical demo, not medical advice."
    )

st.title("ABDM and FHIR document Q&A")
st.caption("Ask a question about the five loaded documents. Answers cite their sources.")

warm_embedder()

if "used" not in st.session_state:
    st.session_state.used = 0

st.write("Try an example:")
for label, text in EXAMPLES:
    st.button(label, key=f"ex_{label}", on_click=set_example, args=(text,))

with st.form("ask_form"):
    st.text_input("Your question", key="question", max_chars=MAX_QUESTION_CHARS)
    submitted = st.form_submit_button("Ask")

if use_saved:
    st.caption("Saved answers are on: no live model calls are made.")
else:
    st.caption(f"Questions left in this session: {max(SESSION_CAP - st.session_state.used, 0)}")

if submitted or st.session_state.pop("run_now", False):
    question = st.session_state.get("question", "").strip()
    saved_result = SAVED.get(normalize(question)) if question else None
    st.session_state.error = None

    if not question:
        st.warning("Type a question first.")
    elif use_saved:
        if saved_result:
            st.session_state.result = with_note(saved_result, "You switched on saved answers.")
        else:
            st.session_state.result = None
            st.warning(
                "There is no saved answer for that question. Saved answers cover the four "
                "example questions only. Switch off saved answers to ask live."
            )
    elif st.session_state.used >= SESSION_CAP:
        st.warning("You have used all the questions for this session. Please come back later.")
    elif not take_daily_slot():
        st.warning("The demo has reached its daily limit. Please try again tomorrow.")
    else:
        st.session_state.used += 1
        try:
            with st.spinner("Searching the documents and writing an answer..."):
                st.session_state.result = run_question(question)
        except Exception as exc:
            st.session_state.used -= 1  # do not charge the visitor for a failed call
            kind, message = describe_error(exc)
            details = f"{type(exc).__name__}: {redact(str(exc))[:500]}"
            print(f"app error [{kind}]: {details}")  # server logs only
            if kind == "busy" and saved_result:
                st.session_state.result = with_note(
                    saved_result, "The live service was busy, so this is a saved answer instead."
                )
            else:
                st.session_state.result = None
                st.session_state.error = {"message": message, "details": details}

if st.session_state.get("error"):
    st.error(st.session_state.error["message"])
    with st.expander("Technical details"):
        st.code(st.session_state.error["details"], language=None)

if st.session_state.get("result"):
    render(st.session_state.result)
