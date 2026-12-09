import json
import math
import os
import re
import sqlite3
import urllib.error
import urllib.request
from contextlib import closing
from datetime import date as date_type
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from root_auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    LoginAttemptLimiter,
    create_session_cookie,
    load_auth_config,
    read_session_csrf,
    verify_csrf_token,
    verify_owner_password,
)

BASE = Path(__file__).resolve().parent
DB_FILE = BASE / "mymoney.db"
BACKUP_DIR = BASE / "backups"
DEFAULT_PEOPLE = ("SP", "NP", "PP")
RESERVED_PEOPLE_NAMES = {
    "backups", "budgets", "charts", "incoming", "journal", "people", "predictions",
    "reports", "restore", "spending",
}
CATEGORIES = (
    "Transport", "Date", "Clothes", "Education", "Medicine",
    "Home", "Others", "Supplies", "Health", "Gift",
)
LEGACY_CATEGORIES = ("Shopping",)
REPORT_CATEGORIES = CATEGORIES + LEGACY_CATEGORIES
MOODS = (
    "Amazing", "Happy", "Peaceful", "Neutral", "Sad", "Angry", "Confused",
    "Moody", "Sensitive", "Frustrated", "Tired", "Overwhelmed", "Anxious",
    "Excited", "Lonely", "Emotional",
)

app = FastAPI(title="MyMoney")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
login_attempt_limiter = LoginAttemptLimiter()
PUBLIC_AUTH_PATHS = {"/api/auth/session", "/api/auth/login"}


def _local_host(host):
    return (host or "").lower().strip("[]") in {"localhost", "127.0.0.1", "::1"}


def _same_origin_request(request):
    origin = request.headers.get("origin")
    if not origin:
        return False
    try:
        parsed = urlsplit(origin)
        origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        request_port = request.url.port or (443 if request.url.scheme == "https" else 80)
    except ValueError:
        return False
    return (
        parsed.scheme == request.url.scheme
        and parsed.hostname is not None
        and parsed.hostname.lower() == (request.url.hostname or "").lower()
        and origin_port == request_port
        and not parsed.username
        and not parsed.password
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    )


@app.middleware("http")
async def protect_financial_api(request: Request, call_next):
    if not request.url.path.startswith("/api/") or request.url.path in PUBLIC_AUTH_PATHS:
        return await call_next(request)

    config = load_auth_config()
    if config is None:
        return JSONResponse(
            {"detail": "Owner authentication is not configured."},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )

    csrf_token = read_session_csrf(
        request.cookies.get(SESSION_COOKIE_NAME),
        config.session_secret,
    )
    if csrf_token is None:
        return JSONResponse(
            {"detail": "Authentication required."},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )

    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if not _same_origin_request(request):
            return JSONResponse(
                {"detail": "A same-origin request is required."},
                status_code=403,
                headers={"Cache-Control": "no-store"},
            )
        if not verify_csrf_token(
            csrf_token,
            request.headers.get("x-csrf-token"),
        ):
            return JSONResponse(
                {"detail": "A valid CSRF token is required."},
                status_code=403,
                headers={"Cache-Control": "no-store"},
            )

    return await call_next(request)


def db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def sync_people_spending(conn, entry_id):
    entry = conn.execute(
        "SELECT person, amount, description, created_at FROM entries WHERE id = ?",
        (entry_id,),
    ).fetchone()
    linked = conn.execute(
        "SELECT id FROM spending WHERE source_entry_id = ?",
        (entry_id,),
    ).fetchone()
    if entry is None or entry["amount"] >= 0:
        if linked:
            conn.execute("DELETE FROM spending WHERE id = ?", (linked["id"],))
        return

    date = entry["created_at"][:10]
    description = entry["description"].strip() or f"People payment: {entry['person']}"
    if linked:
        conn.execute(
            "UPDATE spending SET amount = ?, date = ?, category = 'Others', "
            "description = ?, source_entry_id = ? WHERE id = ?",
            (abs(entry["amount"]), date, description, entry_id, linked["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO spending (amount, date, category, description, source_entry_id) "
            "VALUES (?, ?, 'Others', ?, ?)",
            (abs(entry["amount"]), date, description, entry_id),
        )


with closing(db()) as conn, conn:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            person TEXT NOT NULL,
            amount INTEGER NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS incoming (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            amount INTEGER NOT NULL,
            date TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS spending (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            amount INTEGER NOT NULL,
            date TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            source_entry_id INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            limit_amount INTEGER NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_archived INTEGER NOT NULL DEFAULT 0 CHECK(is_archived IN (0, 1))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS voice_batches (
            request_id TEXT PRIMARY KEY,
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS savings_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK(kind IN ('deposit', 'budget_transfer')),
            amount INTEGER NOT NULL CHECK(amount > 0),
            date TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            budget_id INTEGER,
            budget_name TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS loans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'borrowed' CHECK(kind IN ('borrowed', 'lent')),
            lender TEXT NOT NULL,
            amount INTEGER NOT NULL CHECK(amount > 0),
            date TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS loan_repayments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id INTEGER NOT NULL,
            amount INTEGER NOT NULL CHECK(amount > 0),
            date TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS journal_entries (
            entry_date TEXT PRIMARY KEY,
            primary_mood TEXT,
            feelings_json TEXT NOT NULL DEFAULT '[]',
            journal_text TEXT NOT NULL DEFAULT '',
            skipped INTEGER NOT NULL DEFAULT 0 CHECK(skipped IN (0, 1))
        )
    """)
    loan_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(loans)").fetchall()
    }
    if "kind" not in loan_columns:
        conn.execute(
            "ALTER TABLE loans ADD COLUMN kind TEXT NOT NULL DEFAULT 'borrowed'"
        )
    entry_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(entries)").fetchall()
    }
    if "description" not in entry_columns:
        conn.execute(
            "ALTER TABLE entries ADD COLUMN description TEXT NOT NULL DEFAULT ''"
        )
    incoming_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(incoming)").fetchall()
    }
    if "description" not in incoming_columns:
        conn.execute(
            "ALTER TABLE incoming ADD COLUMN description TEXT NOT NULL DEFAULT ''"
        )
    people_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(people)").fetchall()
    }
    if "is_archived" not in people_columns:
        conn.execute(
            "ALTER TABLE people ADD COLUMN is_archived INTEGER NOT NULL "
            "DEFAULT 0 CHECK(is_archived IN (0, 1))"
        )
    spending_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(spending)").fetchall()
    }
    if "source_entry_id" not in spending_columns:
        conn.execute("ALTER TABLE spending ADD COLUMN source_entry_id INTEGER")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_spending_source_entry "
        "ON spending (source_entry_id) WHERE source_entry_id IS NOT NULL"
    )
    known_people = {
        row["name"].casefold()
        for row in conn.execute("SELECT name FROM people").fetchall()
    }
    existing_names = [
        row["person"]
        for row in conn.execute(
            "SELECT DISTINCT person FROM entries ORDER BY person COLLATE NOCASE"
        ).fetchall()
    ]
    next_order = conn.execute(
        "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM people"
    ).fetchone()[0]
    for name in (*DEFAULT_PEOPLE, *existing_names):
        name = (name or "").strip()
        if not name or name.casefold() in known_people:
            continue
        conn.execute(
            "INSERT INTO people (name, sort_order) VALUES (?, ?)",
            (name, next_order),
        )
        known_people.add(name.casefold())
        next_order += 1
    for row in conn.execute("SELECT id FROM entries WHERE amount < 0").fetchall():
        sync_people_spending(conn, row["id"])


class AmountIn(BaseModel):
    amount: int
    description: Optional[str] = Field(None, max_length=200)


class NewPerson(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)


class OwnerLoginIn(BaseModel):
    password: str = Field(..., min_length=1, max_length=1024)


class IncomingIn(BaseModel):
    amount: int = Field(..., gt=0)
    date: date_type
    description: str = Field("", max_length=200)


class VoiceTranscriptIn(BaseModel):
    transcript: str = Field(..., min_length=1, max_length=6000)


class VoiceTransactionIn(BaseModel):
    kind: Literal["spending", "people", "incoming"]
    amount: int
    date: date_type
    category: Optional[str] = None
    person: Optional[str] = None
    description: str = Field("", max_length=200)


class VoiceCommitIn(BaseModel):
    request_id: str
    transactions: list[VoiceTransactionIn]


def voice_parser_enabled():
    return os.environ.get("MYMONEY_OPENAI_ENABLED") == "1" and bool(
        os.environ.get("OPENAI_API_KEY", "").strip()
    )


def parse_voice_with_openai(transcript, people):
    schema = {
        "type": "object",
        "properties": {
            "transactions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["spending", "people", "incoming", "unclear"]},
                        "amount": {"type": "integer"},
                        "date": {"type": "string"},
                        "category": {"type": "string", "enum": ["", *CATEGORIES]},
                        "person": {"type": "string"},
                        "description": {"type": "string"},
                        "needs_clarification": {"type": "boolean"},
                        "clarification": {"type": "string"},
                    },
                    "required": [
                        "kind", "amount", "date", "category", "person",
                        "description", "needs_clarification", "clarification",
                    ],
                    "additionalProperties": False,
                },
            },
            "clarifications": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["transactions", "clarifications"],
        "additionalProperties": False,
    }
    system = (
        "You extract a user's English personal-finance speech into a reviewable proposal. "
        "Never execute or save transactions. The user's local date is "
        f"{date_type.today().isoformat()}. Valid personal spending categories are: "
        f"{', '.join(CATEGORIES)}. Known People registry names are: "
        f"{', '.join(people) if people else '(none)'}. "
        "Return one item per distinct intended transaction. Resolve conversational "
        "corrections by replacing the earlier proposed value; do not emit both the old "
        "and corrected transaction. Do not duplicate an event as both Received and People. "
        "A named person from the registry is a People transaction when the speech clearly "
        "describes a payment between the user and that person: money the user paid them is "
        "negative; money they paid the user is positive. General gifts or income from "
        "someone not identified as a registered person are Received. If the event could "
        "reasonably be either Received or a positive People payment, use kind 'unclear', "
        "return a clarification, and do not guess. For any unclear transaction kind use "
        "kind 'unclear'. Ordinary purchases/expenses are Spending with a category from "
        "the list; negative People payments are not separate Spending proposals because the "
        "application automatically links each to Others spending. Use the stated date; if "
        "no date is mentioned, use the local date above. If an amount, date, category, "
        "transaction kind, or intended People identity is unclear, do not invent it: use "
        "amount 0, date/category/person empty as appropriate, set needs_clarification true, "
        "and explain what is needed. Use positive amounts for Spending and Received, signed "
        "amounts for People. Use empty strings for inapplicable category/person/description. "
        "Keep descriptions concise and do not invent details."
    )
    payload = {
        "model": "gpt-4o-mini",
        "temperature": 0,
        "max_tokens": 3000,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "mymoney_voice_proposal",
                "strict": True,
                "schema": schema,
            },
        },
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": transcript},
        ],
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            answer = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise HTTPException(503, "The AI parser is rate limited. Please try again shortly.")
        if exc.code in (401, 403):
            raise HTTPException(503, "The AI parser credentials were rejected. Check server configuration.")
        raise HTTPException(502, f"The AI parser request failed (HTTP {exc.code}).")
    except (urllib.error.URLError, TimeoutError):
        raise HTTPException(502, "The AI parser could not be reached. Check the server connection.")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(502, "The AI parser returned an unreadable response.")

    try:
        content = answer["choices"][0]["message"]["content"]
        parsed = json.loads(content)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        raise HTTPException(502, "The AI parser returned an invalid transaction proposal.")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("transactions"), list):
        raise HTTPException(502, "The AI parser returned an invalid transaction proposal.")
    if len(parsed["transactions"]) > 50:
        raise HTTPException(422, "A voice review can contain no more than 50 transactions.")
    clarifications = parsed.get("clarifications")
    if not isinstance(clarifications, list) or not all(
        isinstance(question, str) and len(question) <= 300 for question in clarifications
    ):
        raise HTTPException(502, "The AI parser returned invalid clarification requests.")

    known_people = {name.casefold(): name for name in people}
    transactions = []
    for index, item in enumerate(parsed["transactions"], 1):
        if not isinstance(item, dict):
            raise HTTPException(502, "The AI parser returned an invalid transaction.")
        kind = item.get("kind")
        amount = item.get("amount")
        category = item.get("category")
        person = item.get("person")
        tx_date = item.get("date")
        description = item.get("description")
        needs = item.get("needs_clarification")
        clarification = item.get("clarification")
        if (kind not in ("spending", "people", "incoming", "unclear")
                or isinstance(amount, bool) or not isinstance(amount, int)
                or abs(amount) > 999999999
                or not isinstance(category, str)
                or not isinstance(person, str) or len(person) > 40
                or not isinstance(tx_date, str) or len(tx_date) > 10
                or not isinstance(description, str) or len(description) > 200
                or not isinstance(needs, bool)
                or not isinstance(clarification, str) or len(clarification) > 300):
            raise HTTPException(502, "The AI parser returned an invalid transaction.")
        if category and category not in CATEGORIES:
            category = ""
            needs = True
            clarification = clarification or "Choose a valid spending category."
        if tx_date:
            try:
                date_type.fromisoformat(tx_date)
                if len(tx_date) != 10:
                    raise ValueError
            except ValueError:
                tx_date = ""
                needs = True
                clarification = clarification or "Choose the transaction date."
        if kind == "spending" and category == "":
            needs = True
            clarification = clarification or "Choose a spending category."
        if kind == "people" and person:
            canonical = known_people.get(person.strip().casefold())
            if canonical:
                person = canonical
            else:
                needs = True
                clarification = clarification or f"Confirm the People name '{person}'."
        if amount == 0:
            needs = True
            clarification = clarification or "Confirm the transaction amount."
        transactions.append({
            "id": f"voice-{index}",
            "kind": kind,
            "amount": amount,
            "date": tx_date,
            "category": category,
            "person": person,
            "description": description.strip(),
            "needs_clarification": needs,
            "clarification": clarification,
        })
    return {"transactions": transactions, "clarifications": clarifications}


class SpendingIn(BaseModel):
    amount: int = Field(..., gt=0)
    date: date_type
    category: Literal[
        "Transport", "Date", "Clothes", "Education", "Medicine",
        "Home", "Others", "Supplies", "Health", "Gift",
    ]
    description: str = Field("", max_length=200)


class BudgetIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    limit: int = Field(..., gt=0)
    start_date: date_type
    end_date: date_type


class SavingsEntryIn(BaseModel):
    amount: int = Field(..., gt=0, le=999999999)
    date: date_type
    description: str = Field("", max_length=200)


class SavingsTransferIn(BaseModel):
    amount: int = Field(..., gt=0, le=999999999)
    budget_id: int = Field(..., gt=0)
    date: date_type
    description: str = Field("", max_length=200)


class LoanIn(BaseModel):
    kind: Literal["borrowed", "lent"] = "borrowed"
    lender: str = Field(..., min_length=1, max_length=100)
    amount: int = Field(..., gt=0, le=999999999)
    date: date_type
    description: str = Field("", max_length=200)


class LoanRepaymentIn(BaseModel):
    amount: int = Field(..., gt=0, le=999999999)
    date: date_type
    description: str = Field("", max_length=200)


class JournalEntryIn(BaseModel):
    primary_mood: str = Field(..., min_length=1, max_length=30)
    feelings: list[str] = Field(default_factory=list, max_length=15)
    journal_text: str = Field("", max_length=12000)


JOURNAL_THEME_TERMS = {
    "Food & meals": (
        "breakfast", "brunch", "lunch", "dinner", "meal", "snack", "food",
        "ate", "eaten", "cooked", "restaurant", "cafe", "coffee", "tea",
    ),
    "Activities & events": (
        "walk", "walked", "run", "ran", "workout", "exercise", "worked out",
        "studied", "study", "read", "watched", "visited", "travelled",
        "traveled", "event", "meeting", "class", "concert", "party",
        "appointment", "trip", "hike", "swimming", "dancing", "celebration",
        "errands", "cleaned",
    ),
    "Social interactions": (
        "friend", "friends", "family", "talked", "spoke", "called", "met",
        "partner", "colleague", "coworker", "together",
    ),
    "Purchases mentioned": (
        "spent", "bought", "purchase", "purchased", "paid for", "shopping",
    ),
    "Positive experiences mentioned": (
        "happy", "amazing", "excited", "peaceful", "grateful", "enjoyed",
        "proud", "good day", "great day", "laughed",
        "celebrated", "thankful", "grateful", "succeeded", "supportive",
    ),
    "Difficult experiences mentioned": (
        "sad", "angry", "frustrated", "anxious", "overwhelmed", "lonely",
        "tired", "worried", "stressful", "difficult", "hard day", "upset",
        "argument", "conflict", "disappointed", "nervous", "overloaded",
    ),
}
MOOD_EMOJI = {
    "Amazing": "✨", "Happy": "😊", "Peaceful": "🌿", "Neutral": "😐",
    "Sad": "😔", "Angry": "😠", "Confused": "😕", "Moody": "🌦️",
    "Sensitive": "🫧", "Frustrated": "😣", "Tired": "😴",
    "Overwhelmed": "🫠", "Anxious": "😟", "Excited": "🤩",
    "Lonely": "🌙", "Emotional": "💗",
}
JOURNAL_MOOD_TERMS = MOODS + (
    "calm", "stressed", "nervous", "relieved", "hopeful", "disappointed",
    "content", "irritated", "joyful", "worried", "overloaded",
)
MOOD_TRANSITIONS = (
    "then", "later", "after that", "by evening", "at first", "but",
    "became", "eventually", "by afternoon", "went from",
)


def extract_journal_themes(text):
    """Return only keyword-supported themes with verbatim sentence evidence."""
    extracted = {name: [] for name in JOURNAL_THEME_TERMS}
    for sentence in re.split(r"(?<=[.!?])\s+|\r?\n+", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        folded = sentence.casefold()
        for theme, terms in JOURNAL_THEME_TERMS.items():
            matches = list(dict.fromkeys(
                term for term in terms
                if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", folded)
            ))
            if matches:
                extracted[theme].append({"text": sentence, "mentions": matches})
    transition_pattern = r"\b(?:" + "|".join(
        re.escape(term) for term in MOOD_TRANSITIONS
    ) + r")\b"
    if re.search(transition_pattern, text, re.I):
        shift_sentences = []
        for sentence in re.split(r"(?<=[.!?])\s+|\r?\n+", text):
            moods_in_sentence = [
                mood.lower() for mood in JOURNAL_MOOD_TERMS
                if re.search(r"\b" + re.escape(mood) + r"\b", sentence, re.I)
            ]
            if re.search(transition_pattern, sentence, re.I) and len(set(moods_in_sentence)) >= 2:
                shift_sentences.append({
                    "text": sentence.strip(),
                    "mentions": list(dict.fromkeys(moods_in_sentence)),
                })
        if shift_sentences:
            extracted["Mood changes mentioned"] = shift_sentences
    return [
        {"theme": theme, "evidence": evidence}
        for theme, evidence in extracted.items() if evidence
    ]


def journal_entry_from_row(row):
    entry = dict(row)
    entry["feelings"] = json.loads(entry.pop("feelings_json"))
    entry["skipped"] = bool(entry["skipped"])
    entry["themes"] = extract_journal_themes(entry["journal_text"])
    return entry


def get_journal():
    today = date_type.today().isoformat()
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT entry_date, primary_mood, feelings_json, journal_text, skipped "
            "FROM journal_entries ORDER BY entry_date DESC"
        ).fetchall()
    entries = [journal_entry_from_row(row) for row in rows]
    today_entry = next((entry for entry in entries if entry["entry_date"] == today), None)
    theme_days = {}
    mood_days = {}
    for entry in entries:
        if not entry["skipped"] and entry["primary_mood"]:
            mood_days[entry["primary_mood"]] = mood_days.get(entry["primary_mood"], 0) + 1
        for theme in entry["themes"]:
            theme_days[theme["theme"]] = theme_days.get(theme["theme"], 0) + 1
    recurring = [
        {"theme": theme, "days": days}
        for theme, days in sorted(theme_days.items(), key=lambda item: (-item[1], item[0]))
        if days >= 2
    ]
    recurring_moods = [
        {"name": mood, "emoji": MOOD_EMOJI[mood], "days": days}
        for mood, days in sorted(mood_days.items(), key=lambda item: (-item[1], item[0]))
        if days >= 2
    ]
    reflections = []
    for item in recurring[:3]:
        reflections.append(
            f"You mentioned {item['theme'].lower()} in {item['days']} journal entries. "
            "If useful, notice what stands out to you—without assuming a cause."
        )
    return {
        "today": {
            "date": today,
            "entry": today_entry,
            "show_checkin": today_entry is None,
            "skipped": bool(today_entry and today_entry["skipped"]),
        },
        "moods": [{"name": mood, "emoji": MOOD_EMOJI[mood]} for mood in MOODS],
        "entries": entries,
        "recurring_moods": recurring_moods,
        "recurring_themes": recurring,
        "reflections": reflections,
    }


def valid_person_name(name):
    return (
        isinstance(name, str)
        and 1 <= len(name) <= 40
        and "/" not in name
        and name not in (".", "..")
        and name.casefold() not in RESERVED_PEOPLE_NAMES
    )


def check(person):
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT name FROM people WHERE name = ? COLLATE NOCASE",
            (person.strip(),),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Unknown person")
    return row["name"]


def get_people():
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT p.name, p.is_archived, COALESCE(SUM(e.amount), 0) AS net, "
            "COUNT(e.id) AS entries "
            "FROM people p LEFT JOIN entries e ON e.person = p.name COLLATE NOCASE "
            "GROUP BY p.id ORDER BY p.sort_order, p.id"
        ).fetchall()
    people = [dict(row) for row in rows]
    return {
        "people": [person for person in people if not person["is_archived"]],
        "archived_people": [person for person in people if person["is_archived"]],
    }


def set_person_archived(person, is_archived):
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "UPDATE people SET is_archived = ? WHERE name = ? COLLATE NOCASE",
            (int(is_archived), person.strip()),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Unknown person")
    return get_people()


def get_data(person):
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT id, amount, description, created_at FROM entries "
            "WHERE person = ? COLLATE NOCASE ORDER BY id DESC",
            (person,),
        ).fetchall()
    entries = [dict(r) for r in rows]
    return {"person": person, "net": sum(e["amount"] for e in entries), "entries": entries}


def get_incoming():
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT id, amount, date, description FROM incoming ORDER BY date DESC, id DESC"
        ).fetchall()
    entries = [dict(r) for r in rows]
    return {"total": sum(e["amount"] for e in entries), "entries": entries}


def get_spending(q="", category=""):
    q = (q or "").strip()
    category = (category or "").strip()
    sql = "SELECT id, amount, date, category, description, source_entry_id FROM spending"
    where = []
    params = []
    if category:
        where.append("category = ?")
        params.append(category)
    if q:
        like = "%" + q + "%"
        where.append(
            "(description LIKE ? OR category LIKE ? OR date LIKE ? OR CAST(amount AS TEXT) LIKE ?)"
        )
        params.extend([like, like, like, like])
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY date DESC, id DESC"
    with closing(db()) as conn:
        rows = conn.execute(sql, params).fetchall()
        total = conn.execute("SELECT COALESCE(SUM(amount), 0) AS t FROM spending").fetchone()["t"]
    entries = [dict(r) for r in rows]
    return {
        "total": total,
        "shown_total": sum(e["amount"] for e in entries),
        "filtered": bool(q or category),
        "entries": entries,
    }


def get_savings():
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT id, kind, amount, date, description, budget_id, budget_name "
            "FROM savings_entries ORDER BY date DESC, id DESC"
        ).fetchall()
    entries = [dict(row) for row in rows]
    balance = sum(
        entry["amount"] if entry["kind"] == "deposit" else -entry["amount"]
        for entry in entries
    )
    return {"balance": balance, "entries": entries}


def get_loans():
    with closing(db()) as conn:
        loans = conn.execute(
            "SELECT id, kind, lender, amount, date, description FROM loans "
            "ORDER BY date DESC, id DESC"
        ).fetchall()
        repayments = conn.execute(
            "SELECT id, loan_id, amount, date, description FROM loan_repayments "
            "ORDER BY date DESC, id DESC"
        ).fetchall()
    repayments_by_loan = {}
    for row in repayments:
        repayment = dict(row)
        repayments_by_loan.setdefault(repayment["loan_id"], []).append(repayment)
    entries = []
    for row in loans:
        loan = dict(row)
        loan["repayments"] = repayments_by_loan.get(loan["id"], [])
        loan["repaid"] = sum(payment["amount"] for payment in loan["repayments"])
        loan["outstanding"] = loan["amount"] - loan["repaid"]
        entries.append(loan)
    borrowed = [loan for loan in entries if loan["kind"] == "borrowed"]
    lent = [loan for loan in entries if loan["kind"] == "lent"]
    return {
        "borrowed": {
            "total_borrowed": sum(loan["amount"] for loan in borrowed),
            "total_repaid": sum(loan["repaid"] for loan in borrowed),
            "outstanding": sum(loan["outstanding"] for loan in borrowed),
            "loans": borrowed,
        },
        "lent": {
            "total_lent": sum(loan["amount"] for loan in lent),
            "total_returned": sum(loan["repaid"] for loan in lent),
            "outstanding": sum(loan["outstanding"] for loan in lent),
            "loans": lent,
        },
        # Keep the original aggregate keys for older clients and backup utilities.
        "total_borrowed": sum(loan["amount"] for loan in borrowed),
        "total_repaid": sum(loan["repaid"] for loan in borrowed),
        "outstanding": sum(loan["outstanding"] for loan in borrowed),
        "loans": entries,
    }


def get_budgets():
    today = date_type.today().isoformat()
    budgets = []
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT id, name, limit_amount, start_date, end_date FROM budgets"
        ).fetchall()
        for r in rows:
            spent = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS s FROM spending "
                "WHERE date BETWEEN ? AND ?",
                (r["start_date"], r["end_date"]),
            ).fetchone()["s"]
            limit = r["limit_amount"]
            if r["start_date"] > today:
                status = "upcoming"
            elif r["end_date"] < today:
                status = "ended"
            else:
                status = "active"
            budgets.append({
                "id": r["id"],
                "name": r["name"],
                "limit": limit,
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "spent": spent,
                "remaining": limit - spent,
                "percent": round(spent * 100 / limit),
                "status": status,
            })
    order = {"active": 0, "upcoming": 1, "ended": 2}
    budgets.sort(key=lambda b: (order[b["status"]], b["end_date"], b["id"]))
    return {"budgets": budgets}


# ---------- Reports ----------

def period_range(period, offset):
    """Return (start, end) dates. offset 0 = this period, -1 = previous, and so on.
    Weeks run Sunday to Saturday. Months are calendar months."""
    today = date_type.today()
    if period == "week":
        start = today - timedelta(days=(today.weekday() + 1) % 7) + timedelta(days=7 * offset)
        end = start + timedelta(days=6)
    else:
        total = today.year * 12 + (today.month - 1) + offset
        y, m = divmod(total, 12)
        start = date_type(y, m + 1, 1)
        ny, nm = divmod(total + 1, 12)
        end = date_type(ny, nm + 1, 1) - timedelta(days=1)
    return start, end


def spending_by_category(conn, start, end):
    rows = conn.execute(
        "SELECT category, SUM(amount) AS t FROM spending "
        "WHERE date BETWEEN ? AND ? GROUP BY category",
        (start, end),
    ).fetchall()
    return {r["category"]: r["t"] for r in rows}


def change_text(diff, prev, word):
    if prev == 0:
        return None
    pct = round(abs(diff) * 100 / prev)
    return f"{word} by Rs {abs(diff)} ({pct}%)"


def get_report(period, offset):
    today = date_type.today()
    start_d, end_d = period_range(period, offset)
    pstart_d, pend_d = period_range(period, offset - 1)
    start, end = start_d.isoformat(), end_d.isoformat()
    pstart, pend = pstart_d.isoformat(), pend_d.isoformat()
    prev_name = "last week" if period == "week" else "last month"

    with closing(db()) as conn:
        cur_cat = spending_by_category(conn, start, end)
        prev_cat = spending_by_category(conn, pstart, pend)
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM spending WHERE date BETWEEN ? AND ?", (start, end)
        ).fetchone()["c"]
        biggest = conn.execute(
            "SELECT amount, category, description, date FROM spending "
            "WHERE date BETWEEN ? AND ? ORDER BY amount DESC, id DESC LIMIT 1",
            (start, end),
        ).fetchone()

    total = sum(cur_cat.values())
    prev_total = sum(prev_cat.values())

    categories = []
    for c in REPORT_CATEGORIES:
        cur = cur_cat.get(c, 0)
        prev = prev_cat.get(c, 0)
        if cur == 0 and prev == 0:
            continue
        categories.append({
            "category": c,
            "amount": cur,
            "previous": prev,
            "diff": cur - prev,
            "share": round(cur * 100 / total) if total else 0,
        })
    categories.sort(key=lambda x: (-x["amount"], x["category"]))

    # Average per day, counting only days that have already started
    last_day = min(end_d, today)
    days_counted = (last_day - start_d).days + 1
    average = round(total / days_counted) if days_counted > 0 else 0

    # Short insights
    insights = []
    if total == 0:
        insights.append("No spending records in this period.")
    else:
        top = categories[0]
        insights.append(f"Most spent on {top['category']}: Rs {top['amount']} ({top['share']}% of spending).")
        if prev_total == 0:
            insights.append(f"No spending records {prev_name} to compare.")
        else:
            diff = total - prev_total
            if diff > 0:
                insights.append("Spending is " + change_text(diff, prev_total, "up") + f" vs {prev_name}.")
            elif diff < 0:
                insights.append("Spending is " + change_text(diff, prev_total, "down") + f" vs {prev_name}.")
            else:
                insights.append(f"Spending is the same as {prev_name}.")
            ups = [c for c in categories if c["previous"] > 0 and c["diff"] > 0]
            downs = [c for c in categories if c["previous"] > 0 and c["diff"] < 0]
            if ups:
                u = max(ups, key=lambda x: x["diff"])
                insights.append(f"Biggest increase: {u['category']} (+Rs {u['diff']}).")
            if downs:
                d = min(downs, key=lambda x: x["diff"])
                insights.append(f"Biggest decrease: {d['category']} (-Rs {abs(d['diff'])}).")
    return {
        "period": period,
        "offset": offset,
        "start": start,
        "end": end,
        "insights": insights,
        "spending": {
            "total": total,
            "previous_total": prev_total,
            "count": count,
            "average_per_day": average,
            "biggest": dict(biggest) if biggest else None,
            "categories": categories,
        },
    }


# ---------- Charts & Visual Analytics ----------
# Charts use personal Spending records only.
CHART_SOURCES = ("spending",)
MAX_CHART_DAYS = 3660


def week_start(d):
    """Weeks run Sunday to Saturday, same as the Reports tab."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


def month_start(d):
    return d.replace(day=1)


def next_month(d):
    y, m0 = divmod(d.year * 12 + d.month, 12)
    return date_type(y, m0 + 1, 1)


def all_time_range(conn):
    """From the oldest record to today (or the newest record, if it is later)."""
    today = date_type.today()
    lows, highs = [], [today.isoformat()]
    row = conn.execute("SELECT MIN(date) AS lo, MAX(date) AS hi FROM spending").fetchone()
    if row["lo"]:
        lows.append(row["lo"])
        highs.append(row["hi"])
    start = date_type.fromisoformat(min(lows)) if lows else today
    end = date_type.fromisoformat(max(highs))
    start = max(start, end - timedelta(days=MAX_CHART_DAYS))
    return start, end


def get_charts(start_d=None, end_d=None):
    today = date_type.today()
    today_s = today.isoformat()
    with closing(db()) as conn:
        if start_d is None:
            start_d, end_d = all_time_range(conn)
        start, end = start_d.isoformat(), end_d.isoformat()

        spend_rows = conn.execute(
            "SELECT date, category, amount FROM spending WHERE date BETWEEN ? AND ?",
            (start, end),
        ).fetchall()
        # Budgets that overlap the chosen date range
        budget_rows = conn.execute(
            "SELECT id, name, limit_amount, start_date, end_date FROM budgets "
            "WHERE start_date <= ? AND end_date >= ? ORDER BY end_date, id",
            (end, start),
        ).fetchall()
        budgets = []
        for r in budget_rows:
            spent = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS t FROM spending "
                "WHERE date BETWEEN ? AND ?",
                (r["start_date"], r["end_date"]),
            ).fetchone()["t"]
            limit = r["limit_amount"]
            if r["start_date"] > today_s:
                status = "upcoming"
            elif r["end_date"] < today_s:
                status = "ended"
            else:
                status = "active"
            budgets.append({
                "id": r["id"],
                "name": r["name"],
                "limit": limit,
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "spent": spent,
                "remaining": limit - spent,
                "percent": round(spent * 100 / limit),
                "status": status,
            })
        order = {"active": 0, "upcoming": 1, "ended": 2}
        budgets.sort(key=lambda b: (order[b["status"]], b["end_date"], b["id"]))

    # Empty weekly and monthly buckets, so quiet periods show as zero
    weeks = []
    d = week_start(start_d)
    while d <= end_d:
        weeks.append(d.isoformat())
        d += timedelta(days=7)
    months = []
    d = month_start(start_d)
    while d <= end_d:
        months.append(d.isoformat())
        d = next_month(d)

    series = {
        k: {"weekly": dict.fromkeys(weeks, 0), "monthly": dict.fromkeys(months, 0)}
        for k in CHART_SOURCES
    }
    totals = {k: 0 for k in CHART_SOURCES}

    def add(source, day_s, amount):
        day = date_type.fromisoformat(day_s)
        series[source]["weekly"][week_start(day).isoformat()] += amount
        series[source]["monthly"][month_start(day).isoformat()] += amount
        totals[source] += amount

    cats = {}
    for r in spend_rows:
        cats[r["category"]] = cats.get(r["category"], 0) + r["amount"]
        add("spending", r["date"], r["amount"])
    cat_total = sum(cats.values())
    categories = []
    for c in REPORT_CATEGORIES:
        if cats.get(c, 0) > 0:
            categories.append({
                "category": c,
                "amount": cats[c],
                "share": round(cats[c] * 100 / cat_total),
            })
    categories.sort(key=lambda x: (-x["amount"], x["category"]))

    def trimmed(values):
        # Hide empty buckets that are still in the future
        out = []
        for k in sorted(values):
            if date_type.fromisoformat(k) <= today or values[k] > 0:
                out.append({"start": k, "amount": values[k]})
        return out

    return {
        "start": start,
        "end": end,
        "totals": totals,
        "categories": categories,
        "category_total": cat_total,
        "series": {
            k: {"weekly": trimmed(v["weekly"]), "monthly": trimmed(v["monthly"])}
            for k, v in series.items()
        },
        "budgets": budgets,
    }


# ---------- Budget survival prediction ----------

STATUS_RANK = {"Safe": 0, "Warning": 1, "Likely to exceed": 2}


def judge(expected, room):
    """Compare expected future spending with what is left (room)."""
    if expected > room:
        return "Likely to exceed"
    if room > 0 and expected >= 0.8 * room:
        return "Warning"
    return "Safe"


def get_prediction(budget_id):
    today = date_type.today()
    today_s = today.isoformat()
    with closing(db()) as conn:
        b = conn.execute(
            "SELECT id, name, limit_amount, start_date, end_date FROM budgets WHERE id = ?",
            (budget_id,),
        ).fetchone()
        if b is None:
            raise HTTPException(404, "Budget not found")

        first = conn.execute("SELECT MIN(date) AS d FROM spending").fetchone()["d"]
        if first is None:
            return {"enough_data": False}

        ws = max(date_type.fromisoformat(first), today - timedelta(days=55))
        days = (today - ws).days + 1
        ws_s = ws.isoformat()

        recent_spent = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM spending WHERE date BETWEEN ? AND ?",
            (ws_s, today_s),
        ).fetchone()["s"]
        if recent_spent == 0:
            return {"enough_data": False}

        spent = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM spending WHERE date BETWEEN ? AND ?",
            (b["start_date"], b["end_date"]),
        ).fetchone()["s"]
        cat_rows = conn.execute(
            "SELECT category, SUM(amount) AS t FROM spending "
            "WHERE date BETWEEN ? AND ? GROUP BY category ORDER BY t DESC, category",
            (ws_s, today_s),
        ).fetchall()

    start_d = date_type.fromisoformat(b["start_date"])
    end_d = date_type.fromisoformat(b["end_date"])
    limit = b["limit_amount"]
    budget = {
        "id": b["id"], "name": b["name"], "limit": limit,
        "start_date": b["start_date"], "end_date": b["end_date"], "spent": spent,
    }

    days_left = max(0, (end_d - today).days)
    remaining_days = max(0, (end_d - max(start_d, today + timedelta(days=1))).days + 1)
    if days_left == 0 and remaining_days == 0:
        return {"enough_data": True, "state": "ended", "budget": budget, "overall": None,
                "summary": "This budget has ended, so there is nothing left to predict."}

    weekly_spending = round(recent_spent / days * 7)
    expected_spending = round(recent_spent / days * remaining_days)
    room_limit = limit - spent
    limit_check = {
        "status": judge(expected_spending, room_limit),
        "room": room_limit,
        "expected": expected_spending,
    }
    overall = limit_check["status"]
    summary = (
        f"On track to stay within this spending limit until {b['end_date']}."
        if overall == "Safe"
        else f"Personal Spending may exceed this budget before {b['end_date']}."
    )

    suggestions = []
    if overall != "Safe":
        if remaining_days > 0 and expected_spending > max(room_limit, 0):
            excess_per_week = math.ceil((expected_spending - max(room_limit, 0)) * 7 / remaining_days)
            suggestions.append(f"Reduce personal Spending by about Rs {excess_per_week} per week to stay on track.")
        cat_total = sum(r["t"] for r in cat_rows)
        if cat_total > 0:
            for r in cat_rows[:3]:
                w = round(r["t"] / days * 7)
                share = round(r["t"] * 100 / cat_total)
                suggestions.append(f"Reduce {r['category']}: about Rs {w}/week ({share}% of recorded spending).")
        else:
            suggestions.append("Add Spending records to get category advice.")

    confidence = "Low" if days < 14 else ("Medium" if days < 28 else "High")

    return {
        "enough_data": True,
        "state": "running",
        "budget": budget,
        "confidence": confidence,
        "history_days": days,
        "days_left": days_left,
        "weekly_spending": weekly_spending,
        "next_week": round(recent_spent / days * min(7, days_left)),
        "limit_check": limit_check,
        "overall": overall,
        "summary": summary,
        "suggestions": suggestions,
    }


# ---------- Backup & Restore ----------

BACKUP_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.json$")
MAX_ROWS = 200000


def build_backup():
    """Read every table and return the full backup as a dict."""
    with closing(db()) as conn:
        people = [r["name"] for r in conn.execute(
            "SELECT name FROM people WHERE is_archived = 0 ORDER BY sort_order, id").fetchall()]
        archived_people = [r["name"] for r in conn.execute(
            "SELECT name FROM people WHERE is_archived = 1 ORDER BY sort_order, id").fetchall()]
        entries = [dict(r) for r in conn.execute(
            "SELECT id, person, amount, description, created_at FROM entries ORDER BY id").fetchall()]
        incoming = [dict(r) for r in conn.execute(
            "SELECT id, amount, date, description FROM incoming ORDER BY id").fetchall()]
        spending = [dict(r) for r in conn.execute(
            "SELECT id, amount, date, category, description, source_entry_id "
            "FROM spending ORDER BY id").fetchall()]
        budgets = [dict(r) for r in conn.execute(
            "SELECT id, name, limit_amount, start_date, end_date FROM budgets ORDER BY id").fetchall()]
        voice_batches = [dict(r) for r in conn.execute(
            "SELECT request_id, result_json, created_at FROM voice_batches ORDER BY created_at, request_id"
        ).fetchall()]
        savings_entries = [dict(r) for r in conn.execute(
            "SELECT id, kind, amount, date, description, budget_id, budget_name "
            "FROM savings_entries ORDER BY id"
        ).fetchall()]
        loans = [dict(r) for r in conn.execute(
            "SELECT id, lender, amount, date, description, kind FROM loans ORDER BY id"
        ).fetchall()]
        loan_repayments = [dict(r) for r in conn.execute(
            "SELECT id, loan_id, amount, date, description FROM loan_repayments ORDER BY id"
        ).fetchall()]
        journal_entries = [dict(r) for r in conn.execute(
            "SELECT entry_date, primary_mood, feelings_json, journal_text, skipped "
            "FROM journal_entries ORDER BY entry_date"
        ).fetchall()]
    data = {
        "people": people,
        "archived_people": archived_people,
        "entries": entries,
        "incoming": incoming,
        "spending": spending,
        "budgets": budgets,
        "voice_batches": voice_batches,
        "savings_entries": savings_entries,
        "loans": loans,
        "loan_repayments": loan_repayments,
        "journal_entries": journal_entries,
    }
    return {
        "app": "MyMoney",
        "version": 1,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "counts": counts_of(data),
        "data": data,
    }


def counts_of(data):
    ents = data["entries"]
    return {
        "SP": sum(1 for e in ents if e["person"] == "SP"),
        "NP": sum(1 for e in ents if e["person"] == "NP"),
        "PP": sum(1 for e in ents if e["person"] == "PP"),
        "people": len(data.get("people", DEFAULT_PEOPLE)) + len(data.get("archived_people", [])),
        "archived_people": len(data.get("archived_people", [])),
        "incoming": len(data["incoming"]),
        "spending": len(data["spending"]),
        "budgets": len(data["budgets"]),
        "savings_entries": len(data.get("savings_entries", [])),
        "loans": len(data.get("loans", [])),
        "loan_repayments": len(data.get("loan_repayments", [])),
        "journal_entries": len(data.get("journal_entries", [])),
    }


def write_backup_file(prefix="mymoney-backup"):
    payload = build_backup()
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{prefix}-{stamp}.json"
    n = 2
    while (BACKUP_DIR / name).exists():  # never overwrite an older backup
        name = f"{prefix}-{stamp}-{n}.json"
        n += 1
    (BACKUP_DIR / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return name


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _bad(msg):
    raise HTTPException(422, "Invalid backup file: " + msg)


def _check_date(v, where):
    if not isinstance(v, str):
        _bad(f"{where} has a bad date")
    try:
        date_type.fromisoformat(v)
    except ValueError:
        _bad(f"{where} has a bad date")
    if len(v) != 10:
        _bad(f"{where} has a bad date")


def _check_rows(rows, name):
    if not isinstance(rows, list):
        _bad(f"'{name}' must be a list")
    if len(rows) > MAX_ROWS:
        _bad(f"'{name}' has too many rows")
    ids = set()
    for i, r in enumerate(rows, 1):
        where = f"{name} row {i}"
        if not isinstance(r, dict):
            _bad(f"{where} is not an object")
        if not _is_int(r.get("id")) or r["id"] <= 0:
            _bad(f"{where} has a bad id")
        if r["id"] in ids:
            _bad(f"{where} has a repeated id")
        ids.add(r["id"])
        if not _is_int(r.get("amount")) and name != "budgets":
            _bad(f"{where} has a bad amount")


def validate_backup(payload):
    """Check the backup file. Returns clean data, or raises a 422 error."""
    if not isinstance(payload, dict):
        _bad("the file is not a MyMoney backup")
    if payload.get("app") != "MyMoney":
        _bad("this is not a MyMoney backup")
    if payload.get("version") != 1:
        _bad("unsupported backup version")
    data = payload.get("data")
    if not isinstance(data, dict):
        _bad("missing 'data'")
    clean = {}
    for key in ("entries", "incoming", "spending", "budgets"):
        if key not in data:
            _bad(f"missing '{key}'")
        _check_rows(data[key], key)

    names = data.get("people")
    if names is None:
        names = list(DEFAULT_PEOPLE)
    if not isinstance(names, list) or len(names) > MAX_ROWS:
        _bad("'people' must be a list")
    normalized_names = []
    seen_names = set()
    for i, name in enumerate(names, 1):
        if not isinstance(name, str):
            _bad(f"people row {i} has a bad name")
        name = name.strip()
        if not valid_person_name(name):
            _bad(f"people row {i} has a bad name")
        key = name.casefold()
        if key in seen_names:
            _bad(f"people row {i} repeats a name")
        seen_names.add(key)
        normalized_names.append(name)

    archived_names = data.get("archived_people", [])
    if not isinstance(archived_names, list) or len(archived_names) > MAX_ROWS:
        _bad("'archived_people' must be a list")
    normalized_archived_names = []
    for i, name in enumerate(archived_names, 1):
        if not isinstance(name, str):
            _bad(f"archived people row {i} has a bad name")
        name = name.strip()
        if not valid_person_name(name):
            _bad(f"archived people row {i} has a bad name")
        key = name.casefold()
        if key in seen_names:
            _bad(f"archived people row {i} repeats a name")
        seen_names.add(key)
        normalized_archived_names.append(name)

    for r in data["entries"]:
        name = r.get("person")
        if isinstance(name, str) and name.casefold() not in seen_names:
            name = name.strip()
            if not valid_person_name(name):
                _bad("an entry has a bad person name")
            seen_names.add(name.casefold())
            normalized_names.append(name)
    for name in DEFAULT_PEOPLE:
        if name.casefold() not in seen_names:
            seen_names.add(name.casefold())
            normalized_names.append(name)

    for i, r in enumerate(data["entries"], 1):
        w = f"entries row {i}"
        if not isinstance(r.get("person"), str) or r["person"].casefold() not in seen_names:
            _bad(f"{w} has an unknown person")
        if r["amount"] == 0:
            _bad(f"{w} has amount 0")
        description = r.get("description", "")
        if not isinstance(description, str) or len(description) > 200:
            _bad(f"{w} has a bad description")
        ts = r.get("created_at")
        try:
            datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            _bad(f"{w} has a bad date/time")
    entries_by_id = {r["id"]: r for r in data["entries"]}
    for i, r in enumerate(data["incoming"], 1):
        w = f"incoming row {i}"
        if r["amount"] <= 0:
            _bad(f"{w} has a bad amount")
        _check_date(r.get("date"), w)
        description = r.get("description", "")
        if not isinstance(description, str) or len(description) > 200:
            _bad(f"{w} has a bad description")
    linked_entry_ids = set()
    for i, r in enumerate(data["spending"], 1):
        w = f"spending row {i}"
        if r["amount"] <= 0:
            _bad(f"{w} has a bad amount")
        _check_date(r.get("date"), w)
        if r.get("category") not in REPORT_CATEGORIES:
            _bad(f"{w} has an unknown category")
        d = r.get("description", "")
        if not isinstance(d, str) or len(d) > 200:
            _bad(f"{w} has a bad description")
        source_entry_id = r.get("source_entry_id")
        if source_entry_id is not None:
            if not _is_int(source_entry_id) or source_entry_id <= 0:
                _bad(f"{w} has a bad People transaction link")
            if source_entry_id in linked_entry_ids:
                _bad(f"{w} repeats a People transaction link")
            linked_entry_ids.add(source_entry_id)
            source = entries_by_id.get(source_entry_id)
            if source is None or source["amount"] >= 0:
                _bad(f"{w} has an invalid People transaction link")
            if (r["amount"] != abs(source["amount"]) or r["category"] != "Others"
                    or r["date"] != source["created_at"][:10]):
                _bad(f"{w} does not match its People transaction")
    for i, r in enumerate(data["budgets"], 1):
        w = f"budgets row {i}"
        n = r.get("name")
        if not isinstance(n, str) or not (1 <= len(n.strip()) <= 60):
            _bad(f"{w} has a bad name")
        if not _is_int(r.get("limit_amount")) or r["limit_amount"] <= 0:
            _bad(f"{w} has a bad limit")
        _check_date(r.get("start_date"), w)
        _check_date(r.get("end_date"), w)
        if r["end_date"] < r["start_date"]:
            _bad(f"{w} ends before it starts")
    budget_ids = {row["id"] for row in data["budgets"]}

    raw_savings_entries = data.get("savings_entries", [])
    _check_rows(raw_savings_entries, "savings_entries")
    savings_entries = []
    for i, row in enumerate(raw_savings_entries, 1):
        where = f"savings_entries row {i}"
        if row.get("kind") not in ("deposit", "budget_transfer") or row["amount"] <= 0:
            _bad(f"{where} has a bad transaction")
        _check_date(row.get("date"), where)
        description = row.get("description", "")
        if not isinstance(description, str) or len(description) > 200:
            _bad(f"{where} has a bad description")
        budget_id = row.get("budget_id")
        budget_name = row.get("budget_name")
        if row["kind"] == "budget_transfer":
            if not _is_int(budget_id) or budget_id not in budget_ids:
                _bad(f"{where} has an unknown budget")
            if not isinstance(budget_name, str) or not budget_name.strip():
                _bad(f"{where} has a bad budget name")
        elif budget_id is not None or budget_name is not None:
            _bad(f"{where} has unexpected budget details")
        savings_entries.append({
            "id": row["id"], "kind": row["kind"], "amount": row["amount"],
            "date": row["date"], "description": description,
            "budget_id": budget_id, "budget_name": budget_name,
        })

    raw_loans = data.get("loans", [])
    _check_rows(raw_loans, "loans")
    loans = []
    for i, row in enumerate(raw_loans, 1):
        where = f"loans row {i}"
        lender = row.get("lender")
        kind = row.get("kind", "borrowed")
        if kind not in ("borrowed", "lent"):
            _bad(f"{where} has a bad direction")
        if not isinstance(lender, str) or not (1 <= len(lender.strip()) <= 100):
            _bad(f"{where} has a bad lender")
        if row["amount"] <= 0:
            _bad(f"{where} has a bad amount")
        _check_date(row.get("date"), where)
        description = row.get("description", "")
        if not isinstance(description, str) or len(description) > 200:
            _bad(f"{where} has a bad description")
        loans.append({
            "id": row["id"], "kind": kind, "lender": lender.strip(), "amount": row["amount"],
            "date": row["date"], "description": description,
        })
    loan_ids = {row["id"] for row in loans}

    raw_repayments = data.get("loan_repayments", [])
    _check_rows(raw_repayments, "loan_repayments")
    loan_repayments = []
    repaid_by_loan = {}
    for i, row in enumerate(raw_repayments, 1):
        where = f"loan_repayments row {i}"
        loan_id = row.get("loan_id")
        if not _is_int(loan_id) or loan_id not in loan_ids or row["amount"] <= 0:
            _bad(f"{where} has a bad loan or amount")
        _check_date(row.get("date"), where)
        description = row.get("description", "")
        if not isinstance(description, str) or len(description) > 200:
            _bad(f"{where} has a bad description")
        repaid_by_loan[loan_id] = repaid_by_loan.get(loan_id, 0) + row["amount"]
        loan_repayments.append({
            "id": row["id"], "loan_id": loan_id, "amount": row["amount"],
            "date": row["date"], "description": description,
        })
    for row in loans:
        if repaid_by_loan.get(row["id"], 0) > row["amount"]:
            _bad(f"loan {row['id']} has repayments above its borrowed amount")

    raw_journal_entries = data.get("journal_entries", [])
    if not isinstance(raw_journal_entries, list) or len(raw_journal_entries) > MAX_ROWS:
        _bad("'journal_entries' must be a list")
    journal_entries = []
    seen_journal_dates = set()
    for i, row in enumerate(raw_journal_entries, 1):
        where = f"journal_entries row {i}"
        if not isinstance(row, dict):
            _bad(f"{where} is not an object")
        entry_date = row.get("entry_date")
        _check_date(entry_date, where)
        if entry_date in seen_journal_dates:
            _bad(f"{where} repeats a date")
        seen_journal_dates.add(entry_date)
        primary_mood = row.get("primary_mood")
        skipped = row.get("skipped", 0)
        if skipped not in (0, 1, False, True):
            _bad(f"{where} has a bad skipped status")
        skipped = int(bool(skipped))
        if skipped:
            if primary_mood is not None:
                _bad(f"{where} has a mood on a skipped check-in")
        elif primary_mood not in MOODS:
            _bad(f"{where} has a bad primary mood")
        feelings_json = row.get("feelings_json", "[]")
        if not isinstance(feelings_json, str) or len(feelings_json) > 4000:
            _bad(f"{where} has bad feelings")
        try:
            feelings = json.loads(feelings_json)
        except ValueError:
            _bad(f"{where} has bad feelings")
        if (not isinstance(feelings, list) or len(feelings) > 15
                or any(item not in MOODS for item in feelings)
                or len(set(feelings)) != len(feelings)
                or primary_mood in feelings):
            _bad(f"{where} has bad feelings")
        journal_text = row.get("journal_text", "")
        if not isinstance(journal_text, str) or len(journal_text) > 12000:
            _bad(f"{where} has bad journal text")
        if skipped and (feelings or journal_text):
            _bad(f"{where} has journal data on a skipped check-in")
        journal_entries.append({
            "entry_date": entry_date,
            "primary_mood": primary_mood,
            "feelings_json": json.dumps(feelings, ensure_ascii=False),
            "journal_text": journal_text,
            "skipped": skipped,
        })

    raw_voice_batches = data.get("voice_batches", [])
    if not isinstance(raw_voice_batches, list) or len(raw_voice_batches) > MAX_ROWS:
        _bad("'voice_batches' must be a list")
    voice_batches = []
    seen_request_ids = set()
    for i, batch in enumerate(raw_voice_batches, 1):
        where = f"voice_batches row {i}"
        if not isinstance(batch, dict):
            _bad(f"{where} is not an object")
        request_id = batch.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(
            r"[0-9a-fA-F-]{36}", request_id
        ):
            _bad(f"{where} has a bad request id")
        if request_id in seen_request_ids:
            _bad(f"{where} repeats a request id")
        seen_request_ids.add(request_id)
        result_json = batch.get("result_json")
        if not isinstance(result_json, str) or len(result_json) > 10000:
            _bad(f"{where} has a bad result")
        try:
            result = json.loads(result_json)
        except ValueError:
            _bad(f"{where} has a bad result")
        if not isinstance(result, dict):
            _bad(f"{where} has a bad result")
        created_at = batch.get("created_at")
        try:
            datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            _bad(f"{where} has a bad date/time")
        voice_batches.append({
            "request_id": request_id,
            "result_json": result_json,
            "created_at": created_at,
        })

    clean["people"] = normalized_names
    clean["archived_people"] = normalized_archived_names
    clean["entries"] = [
        {"id": r["id"], "person": r["person"], "amount": r["amount"],
         "description": r.get("description", ""), "created_at": r["created_at"]}
        for r in data["entries"]]
    clean["incoming"] = [
        {"id": r["id"], "amount": r["amount"], "date": r["date"],
         "description": r.get("description", "")} for r in data["incoming"]]
    clean["spending"] = [
        {"id": r["id"], "amount": r["amount"], "date": r["date"], "category": r["category"],
         "description": r.get("description", ""), "source_entry_id": r.get("source_entry_id")}
        for r in data["spending"]]
    clean["budgets"] = [
        {"id": r["id"], "name": r["name"].strip(), "limit_amount": r["limit_amount"],
         "start_date": r["start_date"], "end_date": r["end_date"]} for r in data["budgets"]]
    clean["voice_batches"] = voice_batches
    clean["savings_entries"] = savings_entries
    clean["loans"] = loans
    clean["loan_repayments"] = loan_repayments
    clean["journal_entries"] = journal_entries
    return clean


def apply_restore(clean):
    """Save a safety copy of the current data, then replace it in ONE transaction."""
    safety = write_backup_file("before-restore")
    conn = db()
    try:
        with conn:  # all or nothing
            for t in (
                "voice_batches", "loan_repayments", "loans", "journal_entries", "savings_entries",
                "entries", "incoming", "spending", "budgets", "people",
            ):
                conn.execute(f"DELETE FROM {t}")
            conn.executemany(
                "INSERT INTO people (name, sort_order, is_archived) VALUES (?, ?, ?)",
                [(name, i, 0) for i, name in enumerate(clean["people"])]
                + [(name, i + len(clean["people"]), 1)
                   for i, name in enumerate(clean["archived_people"])])
            conn.executemany(
                "INSERT INTO entries (id, person, amount, description, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [(r["id"], r["person"], r["amount"], r["description"], r["created_at"])
                 for r in clean["entries"]])
            conn.executemany(
                "INSERT INTO incoming (id, amount, date, description) VALUES (?, ?, ?, ?)",
                [(r["id"], r["amount"], r["date"], r["description"])
                 for r in clean["incoming"]])
            conn.executemany(
                "INSERT INTO spending (id, amount, date, category, description, source_entry_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(r["id"], r["amount"], r["date"], r["category"], r["description"],
                  r["source_entry_id"]) for r in clean["spending"]])
            conn.executemany(
                "INSERT INTO budgets (id, name, limit_amount, start_date, end_date) VALUES (?, ?, ?, ?, ?)",
                [(r["id"], r["name"], r["limit_amount"], r["start_date"], r["end_date"]) for r in clean["budgets"]])
            conn.executemany(
                "INSERT INTO voice_batches (request_id, result_json, created_at) "
                "VALUES (?, ?, ?)",
                [(r["request_id"], r["result_json"], r["created_at"])
                 for r in clean["voice_batches"]])
            conn.executemany(
                "INSERT INTO savings_entries "
                "(id, kind, amount, date, description, budget_id, budget_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(r["id"], r["kind"], r["amount"], r["date"], r["description"],
                  r["budget_id"], r["budget_name"]) for r in clean["savings_entries"]])
            conn.executemany(
                "INSERT INTO loans (id, lender, amount, date, description, kind) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(r["id"], r["lender"], r["amount"], r["date"], r["description"], r["kind"])
                 for r in clean["loans"]])
            conn.executemany(
                "INSERT INTO loan_repayments (id, loan_id, amount, date, description) "
                "VALUES (?, ?, ?, ?, ?)",
                [(r["id"], r["loan_id"], r["amount"], r["date"], r["description"])
                 for r in clean["loan_repayments"]])
            conn.executemany(
                "INSERT INTO journal_entries "
                "(entry_date, primary_mood, feelings_json, journal_text, skipped) "
                "VALUES (?, ?, ?, ?, ?)",
                [(r["entry_date"], r["primary_mood"], r["feelings_json"],
                  r["journal_text"], r["skipped"]) for r in clean["journal_entries"]])
            for row in conn.execute("SELECT id FROM entries WHERE amount < 0").fetchall():
                sync_people_spending(conn, row["id"])
    finally:
        conn.close()
    return safety


def backup_path(name):
    if not BACKUP_NAME_RE.match(name):
        raise HTTPException(404, "Backup not found")
    path = BACKUP_DIR / name
    if not path.is_file():
        raise HTTPException(404, "Backup not found")
    return path


def list_backups():
    items = []
    if BACKUP_DIR.is_dir():
        for p in BACKUP_DIR.glob("*.json"):
            info = {"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime,
                    "created_at": None, "counts": None, "valid": False}
            try:
                payload = json.loads(p.read_text(encoding="utf-8"))
                clean = validate_backup(payload)
                info["created_at"] = payload.get("created_at")
                info["counts"] = counts_of(clean)
                info["valid"] = True
            except Exception:
                pass
            items.append(info)
    items.sort(key=lambda i: i["mtime"], reverse=True)
    for i in items:
        del i["mtime"]
    return items


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(request=request, name="pages/app.html")


@app.get("/api/auth/session")
def read_auth_session(request: Request):
    config = load_auth_config()
    if config is None:
        data = {"configured": False, "authenticated": False}
    else:
        csrf_token = read_session_csrf(
            request.cookies.get(SESSION_COOKIE_NAME),
            config.session_secret,
        )
        data = {"configured": True, "authenticated": csrf_token is not None}
        if csrf_token is not None:
            data["csrf_token"] = csrf_token
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/api/auth/login")
def login_owner(data: OwnerLoginIn, request: Request):
    config = load_auth_config()
    if config is None:
        raise HTTPException(503, "Owner authentication is not configured.")
    if request.headers.get("origin") and not _same_origin_request(request):
        raise HTTPException(403, "A same-origin login request is required.")
    if not _local_host(request.url.hostname) and request.url.scheme != "https":
        raise HTTPException(400, "HTTPS is required outside localhost.")

    client = request.client.host if request.client else "unknown"
    if not login_attempt_limiter.allow(client):
        raise HTTPException(429, "Too many sign-in attempts. Try again later.")
    if not verify_owner_password(data.password, config.password_hash):
        raise HTTPException(401, "The owner password is incorrect.")
    login_attempt_limiter.reset(client)

    cookie, csrf_token = create_session_cookie(config.session_secret)
    response = JSONResponse(
        {"authenticated": True, "csrf_token": csrf_token},
        headers={"Cache-Control": "no-store"},
    )
    response.set_cookie(
        SESSION_COOKIE_NAME,
        cookie,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https" or not _local_host(request.url.hostname),
        samesite="strict",
        path="/",
    )
    return response


@app.post("/api/auth/logout")
def logout_owner(request: Request):
    response = JSONResponse(
        {"authenticated": False},
        headers={"Cache-Control": "no-store"},
    )
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=request.url.scheme == "https" or not _local_host(request.url.hostname),
        samesite="strict",
    )
    return response


@app.get("/api/people")
def read_people():
    return get_people()


@app.post("/api/people")
def add_person(data: NewPerson):
    name = data.name.strip()
    if not valid_person_name(name):
        raise HTTPException(422, "Enter a valid person name")
    try:
        with closing(db()) as conn, conn:
            next_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM people"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO people (name, sort_order) VALUES (?, ?)",
                (name, next_order),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "A person with that name already exists")
    return get_people()


@app.post("/api/people/{person_name}/archive")
def archive_person(person_name: str):
    return set_person_archived(person_name, True)


@app.post("/api/people/{person_name}/restore")
def restore_person(person_name: str):
    return set_person_archived(person_name, False)


# Static finance routes must come before the person routes below, otherwise an API path
# could be treated as a person name.
@app.get("/api/voice/status")
def read_voice_status():
    enabled = voice_parser_enabled()
    return {
        "enabled": enabled,
        "provider": "OpenAI" if enabled else None,
        "model": "gpt-4o-mini" if enabled else None,
        "message": None if enabled else (
            "Voice parsing is not configured. Set OPENAI_API_KEY and "
            "MYMONEY_OPENAI_ENABLED=1 in the backend environment."
        ),
    }


@app.post("/api/voice/parse")
def parse_voice(data: VoiceTranscriptIn):
    if not voice_parser_enabled():
        raise HTTPException(
            503,
            "Voice parsing is disabled until OPENAI_API_KEY is configured and "
            "MYMONEY_OPENAI_ENABLED=1 is set on the backend.",
        )
    transcript = data.transcript.strip()
    if not transcript:
        raise HTTPException(422, "Speak or type a transaction before requesting a review.")
    if len(transcript) > 6000:
        raise HTTPException(422, "The transcript is too long to review at once.")
    with closing(db()) as conn:
        people = [row["name"] for row in conn.execute(
            "SELECT name FROM people WHERE is_archived = 0 ORDER BY sort_order, id"
        ).fetchall()]
    proposal = parse_voice_with_openai(transcript, people)
    if not proposal["transactions"] and not proposal["clarifications"]:
        raise HTTPException(422, "No transactions were identified. Add details and try again.")
    return proposal


@app.post("/api/voice/confirm")
def confirm_voice(data: VoiceCommitIn):
    if not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        data.request_id,
    ):
        raise HTTPException(422, "Invalid review request identifier.")
    if not data.transactions or len(data.transactions) > 50:
        raise HTTPException(422, "A review must contain between 1 and 50 transactions.")

    conn = db()
    try:
        with conn:
            reserved = conn.execute(
                "INSERT OR IGNORE INTO voice_batches (request_id, result_json) VALUES (?, '{}')",
                (data.request_id,),
            )
            if reserved.rowcount == 0:
                previous = conn.execute(
                    "SELECT result_json FROM voice_batches WHERE request_id = ?",
                    (data.request_id,),
                ).fetchone()
                if previous is None:
                    raise HTTPException(409, "This review is already being saved. Please retry.")
                result = json.loads(previous["result_json"])
                result["replayed"] = True
                return result

            active_people = {
                row["name"].casefold(): row["name"]
                for row in conn.execute(
                    "SELECT name FROM people WHERE is_archived = 0"
                ).fetchall()
            }
            spending_ids = []
            incoming_ids = []
            people_entry_ids = []
            spending_total = 0
            for item in data.transactions:
                description = item.description.strip()
                if abs(item.amount) > 999999999:
                    raise HTTPException(422, "Amounts must be no greater than Rs 999,999,999.")
                if item.kind == "spending":
                    if item.amount <= 0 or item.category not in CATEGORIES:
                        raise HTTPException(422, "Review each Spending amount and category.")
                    cur = conn.execute(
                        "INSERT INTO spending (amount, date, category, description) "
                        "VALUES (?, ?, ?, ?)",
                        (item.amount, item.date.isoformat(), item.category, description),
                    )
                    spending_ids.append(cur.lastrowid)
                    spending_total += item.amount
                elif item.kind == "incoming":
                    if item.amount <= 0:
                        raise HTTPException(422, "Received amounts must be above 0.")
                    cur = conn.execute(
                        "INSERT INTO incoming (amount, date, description) VALUES (?, ?, ?)",
                        (item.amount, item.date.isoformat(), description),
                    )
                    incoming_ids.append(cur.lastrowid)
                else:
                    if item.amount == 0 or not item.person:
                        raise HTTPException(422, "Review each People amount and person.")
                    person = active_people.get(item.person.strip().casefold())
                    if person is None:
                        raise HTTPException(
                            422,
                            f"'{item.person}' is not an active registered person. "
                            "Add or restore the person, then review again.",
                        )
                    created_at = datetime.combine(
                        item.date, datetime.now().time()
                    ).strftime("%Y-%m-%d %H:%M:%S")
                    cur = conn.execute(
                        "INSERT INTO entries (person, amount, description, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (person, item.amount, description, created_at),
                    )
                    entry_id = cur.lastrowid
                    sync_people_spending(conn, entry_id)
                    people_entry_ids.append(entry_id)
                    if item.amount < 0:
                        spending_total += abs(item.amount)

            result = {
                "saved": True,
                "replayed": False,
                "request_id": data.request_id,
                "people_entry_ids": people_entry_ids,
                "spending_ids": spending_ids,
                "incoming_ids": incoming_ids,
                "personal_spending_impact": spending_total,
            }
            conn.execute(
                "UPDATE voice_batches SET result_json = ? WHERE request_id = ?",
                (json.dumps(result), data.request_id),
            )
        return result
    finally:
        conn.close()


@app.get("/api/incoming")
def read_incoming():
    return get_incoming()


@app.post("/api/incoming")
def add_incoming(data: IncomingIn):
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO incoming (amount, date, description) VALUES (?, ?, ?)",
            (data.amount, data.date.isoformat(), data.description.strip()),
        )
    return get_incoming()


@app.put("/api/incoming/{entry_id}")
def edit_incoming(entry_id: int, data: IncomingIn):
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "UPDATE incoming SET amount = ?, date = ?, description = ? WHERE id = ?",
            (data.amount, data.date.isoformat(), data.description.strip(), entry_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Entry not found")
    return get_incoming()


@app.delete("/api/incoming/{entry_id}")
def delete_incoming(entry_id: int):
    with closing(db()) as conn, conn:
        cur = conn.execute("DELETE FROM incoming WHERE id = ?", (entry_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Entry not found")
    return get_incoming()


@app.get("/api/spending")
def read_spending(q: Optional[str] = "", category: Optional[str] = ""):
    return get_spending(q, category)


@app.post("/api/spending")
def add_spending(data: SpendingIn):
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO spending (amount, date, category, description) VALUES (?, ?, ?, ?)",
            (data.amount, data.date.isoformat(), data.category, data.description.strip()),
        )
    return get_spending()


@app.put("/api/spending/{entry_id}")
def edit_spending(entry_id: int, data: SpendingIn):
    with closing(db()) as conn, conn:
        row = conn.execute(
            "SELECT source_entry_id FROM spending WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Entry not found")
        if row["source_entry_id"] is not None:
            raise HTTPException(409, "Edit this People payment in its People ledger")
        cur = conn.execute(
            "UPDATE spending SET amount = ?, date = ?, category = ?, description = ? WHERE id = ?",
            (data.amount, data.date.isoformat(), data.category, data.description.strip(), entry_id),
        )
    return get_spending()


@app.delete("/api/spending/{entry_id}")
def delete_spending(entry_id: int):
    with closing(db()) as conn, conn:
        row = conn.execute(
            "SELECT source_entry_id FROM spending WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Entry not found")
        if row["source_entry_id"] is not None:
            raise HTTPException(409, "Delete this People payment in its People ledger")
        cur = conn.execute("DELETE FROM spending WHERE id = ?", (entry_id,))
    return get_spending()


@app.get("/api/budgets")
def read_budgets():
    return get_budgets()


@app.post("/api/budgets")
def add_budget(data: BudgetIn):
    name = data.name.strip()
    if not name:
        raise HTTPException(422, "Please type a budget name")
    if data.end_date < data.start_date:
        raise HTTPException(422, "End date must be on or after the start date")
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO budgets (name, limit_amount, start_date, end_date) VALUES (?, ?, ?, ?)",
            (name, data.limit, data.start_date.isoformat(), data.end_date.isoformat()),
        )
    return get_budgets()


@app.put("/api/budgets/{budget_id}")
def edit_budget(budget_id: int, data: BudgetIn):
    name = data.name.strip()
    if not name:
        raise HTTPException(422, "Please type a budget name")
    if data.end_date < data.start_date:
        raise HTTPException(422, "End date must be on or after the start date")
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "UPDATE budgets SET name = ?, limit_amount = ?, start_date = ?, end_date = ? "
            "WHERE id = ?",
            (name, data.limit, data.start_date.isoformat(), data.end_date.isoformat(), budget_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Budget not found")
    return get_budgets()


# Deleting a budget removes ONLY the budget row. No transactions are touched.
@app.delete("/api/budgets/{budget_id}")
def delete_budget(budget_id: int):
    with closing(db()) as conn, conn:
        transfer = conn.execute(
            "SELECT 1 FROM savings_entries "
            "WHERE kind = 'budget_transfer' AND budget_id = ? LIMIT 1",
            (budget_id,),
        ).fetchone()
        if transfer:
            raise HTTPException(
                409,
                "This budget has Savings transfers. Keep it to preserve the funding history.",
            )
        cur = conn.execute("DELETE FROM budgets WHERE id = ?", (budget_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Budget not found")
    return get_budgets()


@app.get("/api/savings")
def read_savings():
    return get_savings()


@app.post("/api/savings")
def add_savings_entry(data: SavingsEntryIn):
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO savings_entries (kind, amount, date, description) "
            "VALUES ('deposit', ?, ?, ?)",
            (data.amount, data.date.isoformat(), data.description.strip()),
        )
    return get_savings()


@app.put("/api/savings/{entry_id}")
def edit_savings_entry(entry_id: int, data: SavingsEntryIn):
    with closing(db()) as conn, conn:
        entry = conn.execute(
            "SELECT kind, amount FROM savings_entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if entry is None:
            raise HTTPException(404, "Savings record not found")
        if entry["kind"] != "deposit":
            raise HTTPException(409, "Budget transfers cannot be edited.")
        balance = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'deposit' THEN amount ELSE -amount END), 0) "
            "FROM savings_entries"
        ).fetchone()[0]
        if balance - entry["amount"] + data.amount < 0:
            raise HTTPException(409, "This change would make the Savings balance negative.")
        conn.execute(
            "UPDATE savings_entries SET amount = ?, date = ?, description = ? WHERE id = ?",
            (data.amount, data.date.isoformat(), data.description.strip(), entry_id),
        )
    return get_savings()


@app.delete("/api/savings/{entry_id}")
def delete_savings_entry(entry_id: int):
    with closing(db()) as conn, conn:
        entry = conn.execute(
            "SELECT kind, amount FROM savings_entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if entry is None:
            raise HTTPException(404, "Savings record not found")
        if entry["kind"] != "deposit":
            raise HTTPException(409, "Budget transfers are permanent history and cannot be deleted.")
        balance = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'deposit' THEN amount ELSE -amount END), 0) "
            "FROM savings_entries"
        ).fetchone()[0]
        if balance - entry["amount"] < 0:
            raise HTTPException(409, "This deposit has already been used by a budget transfer.")
        conn.execute("DELETE FROM savings_entries WHERE id = ?", (entry_id,))
    return get_savings()


@app.post("/api/savings/transfers")
def transfer_savings_to_budget(data: SavingsTransferIn):
    today = date_type.today()
    with closing(db()) as conn, conn:
        budget = conn.execute(
            "SELECT id, name, limit_amount, start_date, end_date FROM budgets WHERE id = ?",
            (data.budget_id,),
        ).fetchone()
        if budget is None:
            raise HTTPException(404, "Budget not found")
        if not (budget["start_date"] <= today.isoformat() <= budget["end_date"]):
            raise HTTPException(422, "Savings can only be transferred to an active budget.")
        if budget["limit_amount"] + data.amount > 999999999:
            raise HTTPException(422, "The resulting budget limit cannot exceed Rs 999,999,999.")
        balance = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'deposit' THEN amount ELSE -amount END), 0) "
            "FROM savings_entries"
        ).fetchone()[0]
        if data.amount > balance:
            raise HTTPException(422, "The transfer is greater than your available Savings balance.")
        conn.execute(
            "UPDATE budgets SET limit_amount = limit_amount + ? WHERE id = ?",
            (data.amount, data.budget_id),
        )
        conn.execute(
            "INSERT INTO savings_entries "
            "(kind, amount, date, description, budget_id, budget_name) "
            "VALUES ('budget_transfer', ?, ?, ?, ?, ?)",
            (
                data.amount, data.date.isoformat(),
                data.description.strip() or f"Transferred to budget {budget['name']}",
                budget["id"], budget["name"],
            ),
        )
    return {
        "savings": get_savings(),
        "budgets": get_budgets(),
    }


@app.get("/api/loans")
def read_loans():
    return get_loans()


@app.post("/api/loans")
def add_loan(data: LoanIn):
    lender = data.lender.strip()
    if not lender:
        raise HTTPException(422, "Enter the lender or recipient name.")
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO loans (kind, lender, amount, date, description) VALUES (?, ?, ?, ?, ?)",
            (data.kind, lender, data.amount, data.date.isoformat(), data.description.strip()),
        )
    return get_loans()


@app.put("/api/loans/{loan_id}")
def edit_loan(loan_id: int, data: LoanIn):
    lender = data.lender.strip()
    if not lender:
        raise HTTPException(422, "Enter the lender or recipient name.")
    with closing(db()) as conn, conn:
        repaid = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM loan_repayments WHERE loan_id = ?",
            (loan_id,),
        ).fetchone()[0]
        loan = conn.execute("SELECT id, kind FROM loans WHERE id = ?", (loan_id,)).fetchone()
        if loan is None:
            raise HTTPException(404, "Loan not found")
        if data.kind != loan["kind"]:
            raise HTTPException(422, "A loan's direction cannot be changed while editing it.")
        if data.amount < repaid:
            payment_type = "returns" if loan["kind"] == "lent" else "repayments"
            raise HTTPException(422, f"The amount cannot be less than {payment_type} already recorded.")
        conn.execute(
            "UPDATE loans SET lender = ?, amount = ?, date = ?, description = ? WHERE id = ?",
            (lender, data.amount, data.date.isoformat(), data.description.strip(), loan_id),
        )
    return get_loans()


@app.delete("/api/loans/{loan_id}")
def delete_loan(loan_id: int):
    with closing(db()) as conn, conn:
        loan = conn.execute("SELECT id FROM loans WHERE id = ?", (loan_id,)).fetchone()
        if loan is None:
            raise HTTPException(404, "Loan not found")
        repayment = conn.execute(
            "SELECT 1 FROM loan_repayments WHERE loan_id = ? LIMIT 1",
            (loan_id,),
        ).fetchone()
        if repayment:
            raise HTTPException(
                409,
                "This loan has repayment history. Remove its repayments first if you need to delete it.",
            )
        conn.execute("DELETE FROM loans WHERE id = ?", (loan_id,))
    return get_loans()


@app.post("/api/loans/{loan_id}/repayments")
def add_loan_repayment(loan_id: int, data: LoanRepaymentIn):
    with closing(db()) as conn, conn:
        loan = conn.execute(
            "SELECT kind, amount FROM loans WHERE id = ?", (loan_id,)
        ).fetchone()
        if loan is None:
            raise HTTPException(404, "Loan not found")
        repaid = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM loan_repayments WHERE loan_id = ?",
            (loan_id,),
        ).fetchone()[0]
        if data.amount > loan["amount"] - repaid:
            action = "return" if loan["kind"] == "lent" else "repayment"
            raise HTTPException(422, f"The {action} is greater than the outstanding balance.")
        conn.execute(
            "INSERT INTO loan_repayments (loan_id, amount, date, description) "
            "VALUES (?, ?, ?, ?)",
            (loan_id, data.amount, data.date.isoformat(), data.description.strip()),
        )
    return get_loans()


@app.delete("/api/loans/repayments/{repayment_id}")
def delete_loan_repayment(repayment_id: int):
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "DELETE FROM loan_repayments WHERE id = ?", (repayment_id,)
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Loan repayment not found")
    return get_loans()


@app.get("/api/journal")
def read_journal():
    return get_journal()


@app.put("/api/journal/{entry_date}")
def save_journal_entry(entry_date: date_type, data: JournalEntryIn):
    if data.primary_mood not in MOODS:
        raise HTTPException(422, "Choose a mood from the available options.")
    if (any(mood not in MOODS for mood in data.feelings)
            or len(set(data.feelings)) != len(data.feelings)
            or data.primary_mood in data.feelings):
        raise HTTPException(422, "Additional feelings must be unique and different from the primary mood.")
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO journal_entries "
            "(entry_date, primary_mood, feelings_json, journal_text, skipped) "
            "VALUES (?, ?, ?, ?, 0) "
            "ON CONFLICT(entry_date) DO UPDATE SET "
            "primary_mood = excluded.primary_mood, feelings_json = excluded.feelings_json, "
            "journal_text = excluded.journal_text, skipped = 0",
            (entry_date.isoformat(), data.primary_mood,
             json.dumps(data.feelings, ensure_ascii=False), data.journal_text),
        )
    return get_journal()


@app.post("/api/journal/{entry_date}/skip")
def skip_journal_checkin(entry_date: date_type):
    with closing(db()) as conn, conn:
        existing = conn.execute(
            "SELECT skipped FROM journal_entries WHERE entry_date = ?",
            (entry_date.isoformat(),),
        ).fetchone()
        if existing and not existing["skipped"]:
            raise HTTPException(409, "This day's journal entry is already complete.")
        conn.execute(
            "INSERT INTO journal_entries "
            "(entry_date, primary_mood, feelings_json, journal_text, skipped) "
            "VALUES (?, NULL, '[]', '', 1) "
            "ON CONFLICT(entry_date) DO UPDATE SET skipped = 1",
            (entry_date.isoformat(),),
        )
    return get_journal()


# Reports only READ data. offset 0 = this period, -1 = previous, -2 = and so on.
@app.get("/api/reports")
def read_report(period: str = "week", offset: int = 0):
    if period not in ("week", "month"):
        raise HTTPException(422, "period must be week or month")
    if offset > 0 or offset < -600:
        raise HTTPException(422, "offset must be 0 or negative")
    return get_report(period, offset)


# Charts only READ data. No start and end = all time.
@app.get("/api/charts")
def read_charts(start: Optional[date_type] = None, end: Optional[date_type] = None):
    if (start is None) != (end is None):
        raise HTTPException(422, "Please give both a start date and an end date")
    if start is not None:
        if end < start:
            raise HTTPException(422, "End date must be on or after the start date")
        if (end - start).days > MAX_CHART_DAYS:
            raise HTTPException(422, "Please choose a range of 10 years or less")
    return get_charts(start, end)


# Predictions only READ data.
@app.get("/api/predictions/{budget_id}")
def read_prediction(budget_id: int):
    return get_prediction(budget_id)


# ----- Backup & Restore -----

@app.get("/api/backups")
def read_backups():
    return {"backups": list_backups()}


@app.post("/api/backups")
def create_backup():
    name = write_backup_file()
    return {"created": name, "backups": list_backups()}


@app.get("/api/backups/{name}/download")
def download_backup(name: str):
    path = backup_path(name)
    return FileResponse(path, filename=path.name, media_type="application/json")


@app.post("/api/backups/{name}/restore")
def restore_saved_backup(name: str):
    path = backup_path(name)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(422, "Invalid backup file: it cannot be read")
    clean = validate_backup(payload)
    safety = apply_restore(clean)
    return {"restored": True, "safety_backup": safety, "counts": counts_of(clean), "backups": list_backups()}


# Step 1 of an upload restore: only checks the file, changes nothing.
@app.post("/api/restore/check")
def check_restore(payload: dict = Body(...)):
    clean = validate_backup(payload)
    return {"ok": True, "created_at": payload.get("created_at"), "counts": counts_of(clean)}


# Step 2: replaces current data (after a safety backup).
@app.post("/api/restore")
def restore_upload(payload: dict = Body(...)):
    clean = validate_backup(payload)
    safety = apply_restore(clean)
    return {"restored": True, "safety_backup": safety, "counts": counts_of(clean), "backups": list_backups()}


@app.get("/api/{person}")
def read(person: str):
    return get_data(check(person))


@app.post("/api/{person}")
def add(person: str, data: AmountIn):
    person = check(person)
    if data.amount == 0:
        raise HTTPException(422, "Amount cannot be 0")
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO entries (person, amount, description) VALUES (?, ?, ?)",
            (person, data.amount, (data.description or "").strip()),
        )
        sync_people_spending(conn, cur.lastrowid)
    return get_data(person)


@app.put("/api/{person}/{entry_id}")
def edit(person: str, entry_id: int, data: AmountIn):
    person = check(person)
    if data.amount == 0:
        raise HTTPException(422, "Amount cannot be 0")
    with closing(db()) as conn, conn:
        if data.description is None:
            cur = conn.execute(
                "UPDATE entries SET amount = ? WHERE id = ? AND person = ? COLLATE NOCASE",
                (data.amount, entry_id, person),
            )
        else:
            cur = conn.execute(
                "UPDATE entries SET amount = ?, description = ? "
                "WHERE id = ? AND person = ? COLLATE NOCASE",
                (data.amount, data.description.strip(), entry_id, person),
            )
        if cur.rowcount == 0:
            raise HTTPException(404, "Entry not found")
        sync_people_spending(conn, entry_id)
    return get_data(person)


@app.delete("/api/{person}/{entry_id}")
def delete(person: str, entry_id: int):
    person = check(person)
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "SELECT id FROM entries WHERE id = ? AND person = ? COLLATE NOCASE",
            (entry_id, person),
        ).fetchone()
        if cur is None:
            raise HTTPException(404, "Entry not found")
        conn.execute("DELETE FROM spending WHERE source_entry_id = ?", (entry_id,))
        cur = conn.execute(
            "DELETE FROM entries WHERE id = ? AND person = ? COLLATE NOCASE",
            (entry_id, person),
        )
    return get_data(person)