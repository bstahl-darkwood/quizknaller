"""
SmartQuiz – Abstimmung (z. B. „Bestes Lebkuchenhaus“) und Bewertung (z. B. Jahresrückblick).

Zwei Arten:
  - "choice": jede Person hat eine Stimme für eine Option (Lebkuchenhaus).
  - "rating": jede Person bewertet jeden Eintrag (z. B. Gruppe 1–4) in mehreren Kriterien mit
    1–4 Punkten, dazu optional Freitext-Fragen (je Eintrag oder einmal insgesamt). Ohne Einträge
    wird eine einzige Sache bewertet (z. B. das Frühstück).
  - "survey": Umfrage mit mehreren Fragen (z. B. „Welcher Weihnachtstyp bist du?“), jede Person
    wählt je Frage eine Antwort. Ergebnis = Verteilung je Frage, ohne Namen.

Ablauf wie beim Quiz: Host legt Titel + Optionen fest, zeigt QR-Code, Leute melden sich mit
Namen an, Host öffnet die Abstimmung, jede Person hat eine Stimme (bis zum Ende änderbar),
Host beendet die Abstimmung und bekommt die Siegerehrung.

Spiel-Codes teilen sich den Namensraum mit den Quiz-Spielen, Spieler nutzen dieselbe
Beitrittsseite. main.py leitet join_game/reconnect_player für Abstimmungs-Codes hierher.
"""

from __future__ import annotations

import re
import secrets
import time

import database as db

MAX_POLLS = 100
MAX_POLL_OPTIONS = 40
MAX_POLL_TITLE = 100
MAX_OPTION_NAME = 60
MAX_OPTION_DETAIL = 80
MAX_VOTERS = 300
MAX_NAME_LENGTH = 20
MAX_CRITERIA = 12
MAX_TEXTS = 4
MAX_CRITERION_NAME = 60
MAX_CRITERION_QUESTION = 140
MAX_SCALE_LABEL = 60
MAX_ICON = 24
MAX_NOTE = 300
SCALE_MAX = 4
MAX_QUESTIONS = 20
MAX_ANSWERS = 10
MAX_QUESTION = 160
MAX_ANSWER = 100
MAX_EMOJI = 16

# code -> Zustand. Wähler sind nach ihrem geheimen Token sortiert (überlebt Socket-Wechsel).
# {
#   "host_token", "host_sid", "kind": "choice" | "rating", "title", "options": [{"name", "detail"}],
#   "criteria": [{"icon", "name", "question", "low", "high"}],   # nur "rating"
#   "texts": [{"question", "per_entry": bool}],                    # nur "rating"
#   "questions": [{"question", "answers": [{"emoji", "text"}]}],   # nur "survey"
#   "state": "lobby" | "open" | "closed",
#   "voters": {token: {"name", "sid", "vote": int | None, "connected": bool,
#                      "scores": {"e:c": 1..4}, "notes": {"e:t" | "-:t": str},
#                      "answers": {"q": Index der Antwort}}},
#   "created": float,
# }
polls: dict[str, dict] = {}

sio = None  # wird von register() gesetzt


def _clean(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _validate_criteria(data) -> list[dict] | str:
    raw = data.get("criteria")
    if not isinstance(raw, list):
        return "Ungültige Kriterien"
    criteria = []
    for item in raw[:MAX_CRITERIA + 1]:
        if not isinstance(item, dict):
            return "Ungültige Kriterien"
        name = _clean(item.get("name"), MAX_CRITERION_NAME)
        if not name:
            continue
        criteria.append({
            "icon": re.sub(r"[^a-z0-9-]", "", str(item.get("icon") or "").lower())[:MAX_ICON],
            "name": name,
            "question": _clean(item.get("question"), MAX_CRITERION_QUESTION),
            "low": _clean(item.get("low"), MAX_SCALE_LABEL),
            "high": _clean(item.get("high"), MAX_SCALE_LABEL),
        })
    if not criteria:
        return "Es braucht mindestens ein Kriterium"
    if len(criteria) > MAX_CRITERIA:
        return f"Höchstens {MAX_CRITERIA} Kriterien"
    return criteria


def _validate_texts(data) -> list[dict] | str:
    raw = data.get("texts") or []
    if not isinstance(raw, list):
        return "Ungültige Freitext-Fragen"
    texts = []
    for item in raw[:MAX_TEXTS + 1]:
        if not isinstance(item, dict):
            return "Ungültige Freitext-Fragen"
        question = _clean(item.get("question"), MAX_CRITERION_QUESTION)
        if question:
            texts.append({"question": question, "per_entry": bool(item.get("per_entry"))})
    if len(texts) > MAX_TEXTS:
        return f"Höchstens {MAX_TEXTS} Freitext-Fragen"
    return texts


def _validate_questions(data) -> list[dict] | str:
    raw = data.get("questions")
    if not isinstance(raw, list):
        return "Ungültige Fragen"
    questions = []
    for item in raw[:MAX_QUESTIONS + 1]:
        if not isinstance(item, dict) or not isinstance(item.get("answers"), list):
            return "Ungültige Fragen"
        question = _clean(item.get("question"), MAX_QUESTION)
        if not question:
            continue
        answers = []
        for a in item["answers"][:MAX_ANSWERS + 1]:
            if not isinstance(a, dict):
                return "Ungültige Antworten"
            text = _clean(a.get("text"), MAX_ANSWER)
            if text:
                answers.append({"emoji": _clean(a.get("emoji"), MAX_EMOJI), "text": text})
        if len(answers) < 2:
            return f"„{question}“ braucht mindestens zwei Antworten"
        if len(answers) > MAX_ANSWERS:
            return f"Höchstens {MAX_ANSWERS} Antworten je Frage"
        questions.append({"question": question, "answers": answers})
    if not questions:
        return "Es braucht mindestens eine Frage"
    if len(questions) > MAX_QUESTIONS:
        return f"Höchstens {MAX_QUESTIONS} Fragen"
    return questions


def validate_options(data) -> dict | str:
    """Gibt die Felder der Abstimmung zurück (kind, title, options, criteria, texts, questions)
    oder eine Fehlermeldung."""
    if not isinstance(data, dict):
        return "Ungültige Abstimmung"
    kind = data.get("kind") or "choice"
    if kind not in ("choice", "rating", "survey"):
        return "Ungültige Art der Abstimmung"
    title = _clean(data.get("title"), MAX_POLL_TITLE)
    if not title:
        return "Bitte gib der Abstimmung einen Titel"
    if kind == "survey":
        questions = _validate_questions(data)
        if isinstance(questions, str):
            return questions
        return {"kind": kind, "title": title, "options": [], "criteria": [], "texts": [],
                "questions": questions}
    raw = data.get("options")
    if not isinstance(raw, list):
        return "Ungültige Optionen"
    options = []
    seen = set()
    for item in raw[:MAX_POLL_OPTIONS + 1]:
        if not isinstance(item, dict):
            return "Ungültige Optionen"
        name = _clean(item.get("name"), MAX_OPTION_NAME)
        if not name:
            continue
        if name.lower() in seen:
            return f"„{name}“ steht doppelt in der Liste"
        seen.add(name.lower())
        options.append({"name": name, "detail": _clean(item.get("detail"), MAX_OPTION_DETAIL)})
    if len(options) > MAX_POLL_OPTIONS:
        return f"Höchstens {MAX_POLL_OPTIONS} Optionen"
    if kind == "choice":
        if len(options) < 2:
            return "Es braucht mindestens zwei Optionen"
        return {"kind": kind, "title": title, "options": options, "criteria": [], "texts": [], "questions": []}
    criteria = _validate_criteria(data)
    if isinstance(criteria, str):
        return criteria
    texts = _validate_texts(data)
    if isinstance(texts, str):
        return texts
    return {"kind": kind, "title": title, "options": options, "criteria": criteria, "texts": texts,
            "questions": []}


def kind_of(poll: dict) -> str:
    return poll.get("kind") or "choice"


def entry_count(poll: dict) -> int:
    """Bewertung ohne Einträge = eine einzige Sache (z. B. das Frühstück)."""
    return max(1, len(poll["options"]))


def required_scores(poll: dict) -> int:
    return entry_count(poll) * len(poll.get("criteria") or [])


def has_voted(poll: dict, voter: dict) -> bool:
    """Abstimmung: Stimme abgegeben. Bewertung: alle Kriterien für alle Einträge vergeben.
    Umfrage: alle Fragen beantwortet."""
    if kind_of(poll) == "survey":
        return len(voter.get("answers") or {}) >= len(poll.get("questions") or []) > 0
    if kind_of(poll) == "rating":
        return len(voter.get("scores") or {}) >= required_scores(poll) > 0
    return voter["vote"] is not None


def has_started(poll: dict, voter: dict) -> bool:
    if kind_of(poll) == "survey":
        return bool(voter.get("answers"))
    if kind_of(poll) == "rating":
        return bool(voter.get("scores")) or any((voter.get("notes") or {}).values())
    return voter["vote"] is not None


def definition(poll: dict) -> dict:
    """Was Host und Handys über die Abstimmung wissen müssen."""
    return {
        "kind": kind_of(poll),
        "title": poll["title"],
        "options": poll["options"],
        "criteria": poll.get("criteria") or [],
        "texts": poll.get("texts") or [],
        "questions": poll.get("questions") or [],
    }


def results(poll: dict) -> dict:
    if kind_of(poll) == "survey":
        return survey_results(poll)
    if kind_of(poll) == "rating":
        return rating_results(poll)
    return choice_results(poll)


def rating_results(poll: dict) -> dict:
    """Durchschnitt je Kriterium und Eintrag, Gesamtpunkte = Summe der Durchschnitte.
    Freitexte kommen ohne Namen zurück."""
    criteria = poll.get("criteria") or []
    texts = poll.get("texts") or []
    n = entry_count(poll)
    names = poll["options"] or [{"name": poll["title"], "detail": ""}]
    voters = list(poll["voters"].values())
    ranking = []
    for e in range(n):
        avgs = []
        raters = 0
        for voter in voters:
            if any(f"{e}:{c}" in (voter.get("scores") or {}) for c in range(len(criteria))):
                raters += 1
        for c in range(len(criteria)):
            vals = [v["scores"][f"{e}:{c}"] for v in voters if f"{e}:{c}" in (v.get("scores") or {})]
            avgs.append(round(sum(vals) / len(vals), 2) if vals else None)
        total = round(sum(a for a in avgs if a is not None), 2)
        ranking.append({"index": e, "name": names[e]["name"], "detail": names[e]["detail"],
                        "averages": avgs, "total": total, "raters": raters})
    ranking.sort(key=lambda r: (-r["total"], r["index"]))
    best = ranking[0]["total"] if ranking else 0
    winners = [r["index"] for r in ranking if best > 0 and r["total"] == best]
    place = 0
    for pos, row in enumerate(ranking):
        if pos == 0 or row["total"] != ranking[pos - 1]["total"]:
            place = pos + 1
        row["place"] = place
    answers = []
    for t, text in enumerate(texts):
        for e in (range(n) if text["per_entry"] else [None]):
            key = f"{'-' if e is None else e}:{t}"
            found = sorted((v.get("notes") or {}).get(key, "") for v in voters)
            found = [a for a in found if a]
            answers.append({"text": t, "entry": e, "answers": found})
    total_votes = sum(1 for v in voters if v.get("scores"))
    return {"kind": "rating", "ranking": ranking, "winners": winners, "total_votes": total_votes,
            "max_total": SCALE_MAX * len(criteria), "answers": answers}


def survey_results(poll: dict) -> dict:
    """Je Frage: Stimmen je Antwort (in der Reihenfolge der Antworten) und die meistgewählte(n)."""
    voters = list(poll["voters"].values())
    questions = []
    for q, question in enumerate(poll.get("questions") or []):
        counts = [0] * len(question["answers"])
        for voter in voters:
            a = (voter.get("answers") or {}).get(str(q))
            if isinstance(a, int) and 0 <= a < len(counts):
                counts[a] += 1
        best = max(counts) if counts else 0
        questions.append({"counts": counts, "total": sum(counts),
                          "winners": [i for i, c in enumerate(counts) if best > 0 and c == best]})
    total_votes = sum(1 for v in voters if v.get("answers"))
    return {"kind": "survey", "questions": questions, "total_votes": total_votes}


def choice_results(poll: dict) -> dict:
    """Stimmen je Option, absteigend sortiert; bei Gleichstand gewinnen alle mit den meisten Stimmen."""
    counts = [0] * len(poll["options"])
    for voter in poll["voters"].values():
        if voter["vote"] is not None and 0 <= voter["vote"] < len(counts):
            counts[voter["vote"]] += 1
    total = sum(counts)
    ranking = sorted(
        ({"index": i, "name": o["name"], "detail": o["detail"], "votes": counts[i]}
         for i, o in enumerate(poll["options"])),
        key=lambda r: (-r["votes"], r["index"]),
    )
    best = ranking[0]["votes"] if ranking else 0
    winners = [r["index"] for r in ranking if best > 0 and r["votes"] == best]
    # Platz mit Gleichstand: 1, 1, 3 …
    place = 0
    for pos, row in enumerate(ranking):
        if pos == 0 or row["votes"] != ranking[pos - 1]["votes"]:
            place = pos + 1
        row["place"] = place
    return {"ranking": ranking, "winners": winners, "total_votes": total}


def host_view(code: str, poll: dict) -> dict:
    voters = sorted(poll["voters"].values(), key=lambda v: v["name"].lower())
    view = {
        "code": code,
        **definition(poll),
        "state": poll["state"],
        "voters": [{"name": v["name"], "voted": has_voted(poll, v), "started": has_started(poll, v),
                    "connected": v["connected"]} for v in voters],
        "votes_cast": sum(1 for v in voters if has_voted(poll, v)),
    }
    if poll["state"] == "closed":
        view["results"] = results(poll)
    return view


def voter_view(code: str, poll: dict, voter: dict, token: str) -> dict:
    view = {
        "code": code,
        "name": voter["name"],
        "player_token": token,
        **definition(poll),
        "state": poll["state"],
        "my_vote": voter["vote"],
        "my_scores": voter.get("scores") or {},
        "my_notes": voter.get("notes") or {},
        "my_answers": voter.get("answers") or {},
    }
    if poll["state"] == "closed":
        view["results"] = results(poll)
    return view


def _save(code: str):
    if code in polls:
        db.save_poll(code, polls[code])


async def _update_host(code: str):
    poll = polls.get(code)
    if poll and poll["host_sid"]:
        await sio.emit("poll_host_update", host_view(code, poll), to=poll["host_sid"])


def _is_host(poll: dict | None, sid: str) -> bool:
    return bool(poll) and poll["host_sid"] == sid


def _find_voter_by_name(poll: dict, name: str):
    for token, voter in poll["voters"].items():
        if voter["name"].lower() == name.lower():
            return token, voter
    return None, None


def _find_voter_by_sid(poll: dict, sid: str):
    for token, voter in poll["voters"].items():
        if voter["sid"] == sid:
            return token, voter
    return None, None


async def _attach(sid: str, code: str, token: str, voter: dict, event: str):
    voter["sid"] = sid
    voter["connected"] = True
    await sio.enter_room(sid, f"poll:{code}")
    await sio.emit(event, voter_view(code, polls[code], voter, token), to=sid)
    _save(code)
    await _update_host(code)


async def join(sid: str, code: str, name: str):
    """Neue Person meldet sich an (oder übernimmt ihren getrennten Platz)."""
    poll = polls[code]
    name = _clean(name, MAX_NAME_LENGTH)
    if not name:
        await sio.emit("error", {"message": "Bitte gib einen Namen ein"}, to=sid)
        return
    token, voter = _find_voter_by_name(poll, name)
    if voter is not None:
        if voter["sid"] == sid:
            return  # Doppelklick
        if voter["connected"]:
            await sio.emit("error", {"message": "Dieser Name ist bereits vergeben"}, to=sid)
            return
        # Platz einer getrennten Person übernehmen – neuer Token, der alte verliert seine Gültigkeit
        poll["voters"].pop(token)
        token = secrets.token_urlsafe(16)
        poll["voters"][token] = voter
        await _attach(sid, code, token, voter, "poll_joined")
        return
    if poll["state"] == "closed":
        await sio.emit("error", {"message": "Die Abstimmung ist schon beendet"}, to=sid)
        return
    if len(poll["voters"]) >= MAX_VOTERS:
        await sio.emit("error", {"message": "Die Abstimmung ist voll"}, to=sid)
        return
    token = secrets.token_urlsafe(16)
    voter = {"name": name, "sid": sid, "vote": None, "connected": True, "scores": {}, "notes": {},
             "answers": {}}
    poll["voters"][token] = voter
    await _attach(sid, code, token, voter, "poll_joined")


async def rejoin(sid: str, code: str, name: str, token: str):
    """Gespeicherte Sitzung auf dem Handy (Neuladen, Standby, Netzwechsel)."""
    poll = polls[code]
    voter = poll["voters"].get(str(token or ""))
    if voter is None or voter["name"].lower() != str(name or "").strip().lower():
        await join(sid, code, name)
        return
    await _attach(sid, code, str(token), voter, "poll_joined")


async def on_disconnect(sid: str) -> bool:
    """True, wenn die Verbindung zu einer Abstimmung gehörte."""
    for code, poll in polls.items():
        if poll["host_sid"] == sid:
            poll["host_sid"] = None  # Abstimmung läuft weiter, Host kann sich wieder verbinden
            return True
        _, voter = _find_voter_by_sid(poll, sid)
        if voter is not None:
            voter["connected"] = False
            voter["sid"] = None
            await _update_host(code)
            return True
    return False


def drop_old_polls():
    cutoff = time.time() - 48 * 3600
    for code in [c for c, p in polls.items() if p.get("created", 0) < cutoff]:
        polls.pop(code, None)
        db.delete_poll(code)


def register(server, new_code, admin_only):
    """Socket-Events anmelden. new_code() liefert einen freien Spiel-Code,
    admin_only schützt die Host-Befehle (Login, siehe auth.py)."""
    global sio
    sio = server

    # Gespeicherte Abstimmungen laden – nach einem Neustart sind alle alten Verbindungen weg
    polls.update(db.load_polls())
    for p in polls.values():
        p["host_sid"] = None
        for voter in p["voters"].values():
            voter["sid"] = None
            voter["connected"] = False

    @sio.event
    @admin_only
    async def create_poll(sid, data):
        checked = validate_options(data)
        if isinstance(checked, str):
            await sio.emit("poll_error", {"message": checked}, to=sid)
            return
        drop_old_polls()
        if len(polls) >= MAX_POLLS:
            await sio.emit("poll_error", {"message": "Zu viele Abstimmungen gleichzeitig"}, to=sid)
            return
        code = new_code()
        host_token = secrets.token_urlsafe(24)
        polls[code] = {
            "host_token": host_token,
            "host_sid": sid,
            **checked,
            "state": "lobby",
            "voters": {},
            "created": time.time(),
        }
        _save(code)
        await sio.emit("poll_created", {"code": code, "host_token": host_token}, to=sid)
        await _update_host(code)

    @sio.event
    @admin_only
    async def reconnect_poll_host(sid, data):
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not poll or not secrets.compare_digest(str((data or {}).get("token") or ""), poll["host_token"]):
            await sio.emit("poll_reconnect_failed", {}, to=sid)
            return
        poll["host_sid"] = sid
        await _update_host(code)

    @sio.event
    @admin_only
    async def update_poll_options(sid, data):
        """Optionen nachträglich ändern – nur solange noch niemand abstimmen konnte."""
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not _is_host(poll, sid):
            return
        if poll["state"] != "lobby":
            await sio.emit("poll_error", {"message": "Die Abstimmung läuft schon"}, to=sid)
            return
        checked = validate_options(data)
        if isinstance(checked, str):
            await sio.emit("poll_error", {"message": checked}, to=sid)
            return
        poll.update(checked)
        for voter in poll["voters"].values():   # in der Lobby kann noch niemand bewertet haben
            voter["vote"] = None
            voter["scores"] = {}
            voter["notes"] = {}
            voter["answers"] = {}
        _save(code)
        await sio.emit("poll_options", definition(poll), room=f"poll:{code}")
        await _update_host(code)

    @sio.event
    @admin_only
    async def open_poll(sid, data):
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not _is_host(poll, sid) or poll["state"] == "open":
            return
        poll["state"] = "open"
        _save(code)
        await sio.emit("poll_state", {"state": "open"}, room=f"poll:{code}")
        await _update_host(code)

    @sio.event
    @admin_only
    async def close_poll(sid, data):
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not _is_host(poll, sid) or poll["state"] != "open":
            return
        poll["state"] = "closed"
        _save(code)
        await sio.emit("poll_state", {"state": "closed", "results": results(poll)}, room=f"poll:{code}")
        await _update_host(code)

    @sio.event
    @admin_only
    async def delete_poll(sid, data):
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not _is_host(poll, sid):
            return
        polls.pop(code, None)
        db.delete_poll(code)
        await sio.emit("poll_deleted", {"message": "Die Abstimmung wurde beendet."}, room=f"poll:{code}")

    @sio.event
    async def cast_vote(sid, data):
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not poll:
            return
        _, voter = _find_voter_by_sid(poll, sid)
        if voter is None:
            return
        if poll["state"] != "open":
            msg = "Die Abstimmung ist schon beendet" if poll["state"] == "closed" else "Die Abstimmung hat noch nicht begonnen"
            await sio.emit("error", {"message": msg}, to=sid)
            return
        if kind_of(poll) != "choice":
            return
        option = (data or {}).get("option")
        if not isinstance(option, int) or isinstance(option, bool) or not 0 <= option < len(poll["options"]):
            return
        voter["vote"] = option
        _save(code)
        await sio.emit("vote_saved", {"option": option}, to=sid)
        await _update_host(code)

    async def _rating_voter(sid, data):
        """Person + Abstimmung für Bewertungs-Events, sonst None (mit Fehlermeldung, wenn nicht offen)."""
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not poll or kind_of(poll) != "rating":
            return None, None, None
        _, voter = _find_voter_by_sid(poll, sid)
        if voter is None:
            return None, None, None
        if poll["state"] != "open":
            msg = "Die Bewertung ist schon beendet" if poll["state"] == "closed" else "Die Bewertung hat noch nicht begonnen"
            await sio.emit("error", {"message": msg}, to=sid)
            return None, None, None
        voter.setdefault("scores", {})
        voter.setdefault("notes", {})
        return code, poll, voter

    def _int(value):
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @sio.event
    async def cast_rating(sid, data):
        """Eine Zahl 1–4 für Eintrag × Kriterium. Bis zum Ende änderbar."""
        code, poll, voter = await _rating_voter(sid, data)
        if not poll:
            return
        entry = _int(data.get("entry"))
        criterion = _int(data.get("criterion"))
        value = _int(data.get("value"))
        if (entry is None or not 0 <= entry < entry_count(poll)
                or criterion is None or not 0 <= criterion < len(poll["criteria"])
                or value is None or not 1 <= value <= SCALE_MAX):
            return
        was_done = has_voted(poll, voter)
        voter["scores"][f"{entry}:{criterion}"] = value
        _save(code)
        await sio.emit("rating_saved", {"entry": entry, "criterion": criterion, "value": value}, to=sid)
        if was_done != has_voted(poll, voter) or len(voter["scores"]) == 1:
            await _update_host(code)

    @sio.event
    async def cast_note(sid, data):
        """Freitext-Antwort. entry = None bei Fragen, die nur einmal gestellt werden."""
        code, poll, voter = await _rating_voter(sid, data)
        if not poll:
            return
        t = _int(data.get("text"))
        if t is None or not 0 <= t < len(poll["texts"]):
            return
        entry = data.get("entry")
        if poll["texts"][t]["per_entry"]:
            entry = _int(entry)
            if entry is None or not 0 <= entry < entry_count(poll):
                return
            key = f"{entry}:{t}"
        else:
            entry = None
            key = f"-:{t}"
        value = " ".join(str(data.get("value") or "").split())[:MAX_NOTE]
        started = has_started(poll, voter)
        if value:
            voter["notes"][key] = value
        else:
            voter["notes"].pop(key, None)
        _save(code)
        await sio.emit("note_saved", {"entry": entry, "text": t, "value": value}, to=sid)
        if started != has_started(poll, voter):
            await _update_host(code)


    @sio.event
    async def cast_answer(sid, data):
        """Umfrage: eine Antwort je Frage. Bis zum Ende änderbar."""
        code = str((data or {}).get("code") or "").upper()
        poll = polls.get(code)
        if not poll or kind_of(poll) != "survey":
            return
        _, voter = _find_voter_by_sid(poll, sid)
        if voter is None:
            return
        if poll["state"] != "open":
            msg = "Die Umfrage ist schon beendet" if poll["state"] == "closed" else "Die Umfrage hat noch nicht begonnen"
            await sio.emit("error", {"message": msg}, to=sid)
            return
        q = _int(data.get("question"))
        a = _int(data.get("answer"))
        questions = poll.get("questions") or []
        if q is None or not 0 <= q < len(questions) or a is None or not 0 <= a < len(questions[q]["answers"]):
            return
        answers = voter.setdefault("answers", {})
        before = (has_started(poll, voter), has_voted(poll, voter))
        answers[str(q)] = a
        _save(code)
        await sio.emit("answer_saved", {"question": q, "answer": a}, to=sid)
        if before != (has_started(poll, voter), has_voted(poll, voter)):
            await _update_host(code)
