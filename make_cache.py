"""Save live answers to the example questions, for the app's "saved answers" mode.

Run locally while the language model is healthy:

    python make_cache.py

Then commit saved_answers/examples.json. The app shows these answers when a visitor
switches on saved answers, or automatically when the live model service is busy.
"""

import json
import os
import sys
import time
from pathlib import Path

import ask  # loads .env
import psycopg
from pgvector.psycopg import register_vector

from examples import EXAMPLES

OUT_PATH = Path("saved_answers/examples.json")


def main():
    answers = []
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        register_vector(conn)
        for _label, question in EXAMPLES:
            print("Asking:", question)
            result = ask.ask(conn, question)
            if not result["answer"].strip():
                sys.exit("Got an empty answer. Try again when the model service is healthy.")
            print("  model:", result["model"], "| answer starts:", result["answer"][:70].replace("\n", " "))
            answers.append({"question": question, "result": result})

    OUT_PATH.parent.mkdir(exist_ok=True)
    payload = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "answers": answers}
    OUT_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {len(answers)} answers to {OUT_PATH}. Read them, then commit the file.")


if __name__ == "__main__":
    main()
