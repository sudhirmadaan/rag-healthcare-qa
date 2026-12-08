"""Streamlit front end for rag-healthcare-qa.

Run locally:  streamlit run app.py
Deployed:     set DATABASE_URL and GEMINI_API_KEY in the host's secrets settings.
"""

import os
import re
import threading
import time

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

# Limits that protect the free-tier quota of a public demo.
SESSION_CAP = int(os.environ.get("APP_SESSION_CAP", "10"))
DAILY_CAP = int(os.environ.get("APP_DAILY_CAP", "200"))
MAX_QUESTION_CHARS = 300

REPO_URL = "https://github.com/sudhirmadaan/rag-healthcare-qa"
REFUSAL = "I can't find that in the documents."

EXAMPLES = [
    ("What is a Health Information Provider (HIP)?", "What is a Health Information Provider (HIP) in ABDM?"),
    ("How do I create a consent request?", "How do you create a consent request in the ABDM sandbox?"),
    ("What is the HIE-CM for?", "What is the Health Information Exchange and Consent Manager (HIE-CM) for?"),
    ("A question the documents can't answer", "What does ABDM sandbox access cost per month?"),
]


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


def cited_numbers(answer: str) -> set[int]:
    return {int(n) for n in re.findall(r"\[(\d+)\]", answer)}


def render(result: dict):
    answer = result["answer"].strip()
    if answer.startswith(REFUSAL):
        st.info(f"{answer} The documents loaded in this demo do not answer that question.")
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

st.caption(f"Questions left in this session: {max(SESSION_CAP - st.session_state.used, 0)}")

if submitted or st.session_state.pop("run_now", False):
    question = st.session_state.get("question", "").strip()
    if not question:
        st.warning("Type a question first.")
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
            st.session_state.result = None
            st.session_state.used -= 1  # do not charge the visitor for a failed call
            print(f"app error: {type(exc).__name__}")  # type only, never the message
            if isinstance(exc, RuntimeError) and "All models failed" in str(exc):
                st.error(
                    "The language model service is busy right now (this demo uses a free tier). "
                    "Please try again in a minute."
                )
            else:
                st.error("Something went wrong while answering. Please try again in a moment.")

if st.session_state.get("result"):
    render(st.session_state.result)
