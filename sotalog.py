#!/usr/bin/env python3
"""
sotalog - a small console (curses) logger for Summits On The Air activations.

* Setup screen: station callsign, summit reference, activation date.
* Logging screen: one QSO per Enter; band/mode stick between QSOs.
* The ADIF file is rewritten after every change, so it is always current
  and a crash or dead battery never costs you the log.  Re-running with the
  same callsign/summit/date resumes the existing file.

Standard library only (Python 3.8+).  Usage:
    ./sotalog.py [-d LOGDIR]        start (or resume) an activation
    ./sotalog.py --load FILE.adi    re-open a log this program wrote, to edit it
"""
import argparse
import curses
import os
import re
import shutil
import sys
import tempfile
from collections import namedtuple
from datetime import datetime, timezone

VERSION = "0.2"
BANDS = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m",
         "12m", "10m", "6m", "2m", "70cm", "23cm"]
MODES = ["SSB", "CW", "FM", "AM", "FT8", "FT4", "RTTY"]
QUALIFY_QSOS = 4  # QSOs needed for an activation to score

CALL_RE = re.compile(r"^(?=.*\d)(?=.*[A-Z])[A-Z0-9]+(?:/[A-Z0-9]+){0,2}$")
REF_RE = re.compile(r"^[A-Z0-9]{1,4}/[A-Z0-9]{2,3}-\d{3}$")  # W6/CT-001, G/LD-001

Session = namedtuple("Session", "call summit date")  # date is YYYYMMDD
ADIF_ORDER = ["CALL", "QSO_DATE", "TIME_ON", "BAND", "MODE", "SOTA_REF", "COMMENT"]
STATION_KEYS = ("STATION_CALLSIGN", "MY_SOTA_REF")
COLORS = {}


# --------------------------------------------------------------------------
# Helpers: time, validation
# --------------------------------------------------------------------------
def utcnow():
    return datetime.now(timezone.utc)


def fmt_date(d):
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def normalize_date(s):
    s = s.strip().replace("-", "").replace("/", "")
    try:
        datetime.strptime(s, "%Y%m%d")
    except ValueError:
        return None
    return s


def normalize_time(s):
    s = s.strip().replace(":", "")
    if re.fullmatch(r"\d{4}", s) and int(s[:2]) < 24 and int(s[2:]) < 60:
        return s
    return None


def normalize_band(s):
    s = s.strip().lower()
    if s.isdigit():
        s += "m"
    return s if s in BANDS else None


# --------------------------------------------------------------------------
# ADIF read / write
# --------------------------------------------------------------------------
def adif_field(name, value):
    value = str(value)
    return f"<{name}:{len(value)}>{value}"


def write_adif(path, sess, qsos):
    header = (
        "SOTA activation log\n"
        + adif_field("ADIF_VER", "3.1.4")
        + adif_field("PROGRAMID", "sotalog")
        + adif_field("PROGRAMVERSION", VERSION)
        + adif_field("CREATED_TIMESTAMP", utcnow().strftime("%Y%m%d %H%M%S"))
        + adif_field("APP_SOTALOG_CALL", sess.call)
        + adif_field("APP_SOTALOG_SUMMIT", sess.summit)
        + adif_field("APP_SOTALOG_DATE", sess.date)
        + "\n<EOH>\n\n"
    )
    lines = []
    for q in qsos:
        parts = [adif_field("STATION_CALLSIGN", sess.call),
                 adif_field("MY_SOTA_REF", sess.summit)]
        parts += [adif_field(k, q[k]) for k in ADIF_ORDER if q.get(k)]
        # keep any extra fields found in a loaded file (FREQ, RST_SENT, ...)
        parts += [adif_field(k, v) for k, v in q.items()
                  if k not in ADIF_ORDER and k not in STATION_KEYS and v]
        lines.append("".join(parts) + "<EOR>")
    text = header + "\n".join(lines) + ("\n" if lines else "")

    # Atomic replace: never leave a half-written log behind.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="ascii", errors="replace") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


FIELD_RE = re.compile(r"<([A-Za-z0-9_]+):(\d+)(?::[A-Za-z])?>")


def parse_fields(chunk):
    rec, pos = {}, 0
    while True:
        m = FIELD_RE.search(chunk, pos)
        if not m:
            return rec
        start, n = m.end(), int(m.group(2))
        rec[m.group(1).upper()] = chunk[start:start + n]
        pos = start + n


def read_adif(path):
    """Returns (header_fields, [qso dicts])."""
    with open(path, encoding="ascii", errors="replace") as fh:
        text = fh.read()
    eoh = text.upper().find("<EOH>")
    header = parse_fields(text[:eoh]) if eoh >= 0 else {}
    body = text[eoh + 5:] if eoh >= 0 else text
    recs = (parse_fields(c) for c in re.split(r"<EOR>", body, flags=re.I))
    return header, [r for r in recs if "CALL" in r]


def load_session(path):
    """Rebuild (Session, qsos) from an ADIF file written by this program."""
    header, qsos = read_adif(path)
    first = qsos[0] if qsos else {}
    call = (header.get("APP_SOTALOG_CALL") or first.get("STATION_CALLSIGN", "")).upper()
    summit = (header.get("APP_SOTALOG_SUMMIT") or first.get("MY_SOTA_REF", "")).upper()
    date = normalize_date(header.get("APP_SOTALOG_DATE") or
                          min((q["QSO_DATE"] for q in qsos if q.get("QSO_DATE")), default=""))
    if not (CALL_RE.match(call) and REF_RE.match(summit) and date):
        raise ValueError("this doesn't look like a log written by sotalog "
                         "(station callsign, summit or date not found)")
    return Session(call, summit, date), qsos


def make_filename(sess):
    safe = lambda s: s.replace("/", "-")
    return f"{safe(sess.call)}_{safe(sess.summit)}_{sess.date}.adi"


# --------------------------------------------------------------------------
# Tiny curses widgets
# --------------------------------------------------------------------------
class Field:
    def __init__(self, key, label, value="", width=16, maxlen=None, upper=True,
                 choices=None, placeholder=None, hint=""):
        self.key, self.label, self.value = key, label, value
        self.width, self.maxlen = width, maxlen or width
        self.upper, self.choices = upper, choices
        self.placeholder, self.hint = placeholder, hint


def put(win, y, x, text, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    try:
        win.addstr(y, x, text[: max(0, w - x - 1)], attr)
    except curses.error:
        pass


def init_colors():
    COLORS.clear()
    if not curses.has_colors():
        return
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    curses.init_pair(1, curses.COLOR_GREEN, bg)
    curses.init_pair(2, curses.COLOR_RED, bg)
    COLORS["ok"] = curses.color_pair(1)
    COLORS["err"] = curses.color_pair(2) | curses.A_BOLD


def cycle(f, step):
    items = [c.lower() for c in f.choices]
    cur = f.value.strip().lower()
    i = items.index(cur) if cur in items else (-1 if step > 0 else 0)
    f.value = f.choices[(i + step) % len(f.choices)]


def edit_field(f, ch):
    """Apply a keypress to a field. Returns True if the key was consumed."""
    if ch in (curses.KEY_BACKSPACE, 127, 8):
        f.value = f.value[:-1]
    elif ch == 21:  # Ctrl-U
        f.value = ""
    elif f.choices and ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
        cycle(f, 1 if ch == curses.KEY_RIGHT else -1)
    elif 32 <= ch <= 126:
        if len(f.value) < f.maxlen:
            f.value += chr(ch).upper() if f.upper else chr(ch)
    else:
        return False
    return True


LABEL_W = 18


def draw_form(win, fields, idx, top):
    for i, f in enumerate(fields):
        y, x = top + i, 2 + LABEL_W
        put(win, y, 2, f.label)
        if f.value:
            shown, attr = f.value, curses.A_UNDERLINE
        elif f.placeholder:
            shown, attr = f.placeholder(), curses.A_DIM
        else:
            shown, attr = "", curses.A_UNDERLINE
        if len(shown) > f.width:
            shown = shown[-f.width:]
        if i == idx:
            attr |= curses.A_REVERSE
        put(win, y, x, shown.ljust(f.width), attr)
        if f.hint:
            put(win, y, x + f.width + 2, f.hint, curses.A_DIM)


def place_cursor(win, fields, idx, top):
    f = fields[idx]
    h, w = win.getmaxyx()
    try:
        win.move(min(top + idx, h - 1),
                 min(2 + LABEL_W + min(len(f.value), f.width), w - 1))
    except curses.error:
        pass


def confirm(win, y, prompt):
    h, w = win.getmaxyx()
    put(win, min(y, h - 1), 0, ("  " + prompt).ljust(w - 1), COLORS.get("err", 0))
    win.refresh()
    win.timeout(-1)
    ch = win.getch()
    win.timeout(1000)
    return ch in (ord("y"), ord("Y"))


# --------------------------------------------------------------------------
# Setup screen
# --------------------------------------------------------------------------
def validate_setup(fields):
    call = fields[0].value.strip().upper()
    summit = fields[1].value.strip().upper()
    date = normalize_date(fields[2].value)
    if not CALL_RE.match(call):
        return None, "That doesn't look like a callsign.", 0
    if not REF_RE.match(summit):
        return None, "Summit reference should look like W6/CT-001.", 1
    if not date:
        return None, "Date should be YYYY-MM-DD.", 2
    return Session(call, summit, date), None, 0


def setup_screen(stdscr, last_call):
    fields = [
        Field("call", "Station callsign", last_call, width=16),
        Field("summit", "Summit reference", "", width=16, hint="e.g. W6/CT-001"),
        Field("date", "Activation date", utcnow().strftime("%Y-%m-%d"),
              width=12, maxlen=10, hint="UTC, YYYY-MM-DD"),
    ]
    idx = 1 if last_call else 0
    msg = None
    stdscr.timeout(-1)
    while True:
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        put(stdscr, 0, 0, " SOTA Logger - activation setup".ljust(w - 1), curses.A_REVERSE)
        draw_form(stdscr, fields, idx, 2)
        if msg:
            put(stdscr, 6, 2, msg, COLORS.get("err", 0))
        put(stdscr, h - 1, 0, " Enter:next/start  Tab:next  ^U:clear  Esc:quit".ljust(w - 1),
            curses.A_REVERSE)
        place_cursor(stdscr, fields, idx, 2)
        ch = stdscr.getch()
        msg = None
        if ch == 27:
            return None
        elif ch in (9, curses.KEY_DOWN):
            idx = (idx + 1) % len(fields)
        elif ch in (curses.KEY_BTAB, curses.KEY_UP):
            idx = (idx - 1) % len(fields)
        elif ch in (10, 13, curses.KEY_ENTER):
            if idx < len(fields) - 1:
                idx += 1
            else:
                sess, msg, bad = validate_setup(fields)
                if sess:
                    return sess
                idx = bad
        else:
            edit_field(fields[idx], ch)


# --------------------------------------------------------------------------
# Logging screen
# --------------------------------------------------------------------------
def make_fields(sess, band="40m", mode="SSB"):
    return [
        Field("CALL", "Other station", width=16, maxlen=16),
        Field("COMMENT", "Comments", width=50, maxlen=80),
        Field("TIME_ON", "Time (UTC)", width=6, maxlen=5,
              placeholder=lambda: utcnow().strftime("%H%M"), hint="blank = now"),
        Field("SOTA_REF", "Other summit", width=16, maxlen=16,
              hint="S2S only; added to comments"),
        Field("BAND", "Band", band, width=6, upper=False, choices=BANDS, hint="Left/Right cycles"),
        Field("MODE", "Mode", mode, width=6, choices=MODES, hint="Left/Right cycles"),
        Field("QSO_DATE", "Date", width=10, maxlen=10,
              placeholder=lambda: fmt_date(sess.date), hint="blank = activation date"),
    ]


def strip_s2s(comment, ref):
    """Undo the automatic 'S2S <ref>' prefix so it isn't doubled when editing."""
    tag = f"S2S {ref}"
    if ref and comment.upper().startswith(tag.upper()):
        return comment[len(tag):].lstrip()
    return comment


def build_qso(fields, sess):
    """Returns (qso, error, key_of_bad_field)."""
    v = {f.key: f.value.strip() for f in fields}
    call = v["CALL"].upper()
    if not CALL_RE.match(call):
        return None, "Other station's callsign looks invalid.", "CALL"
    ref = v["SOTA_REF"].upper()
    if ref and not REF_RE.match(ref):
        return None, "Other summit should look like W6/CT-001 (or leave blank).", "SOTA_REF"
    band = normalize_band(v["BAND"])
    if not band:
        return None, "Unknown band. Use Left/Right to pick one.", "BAND"
    mode = v["MODE"].upper()
    if mode not in MODES:
        return None, "Unknown mode. Use Left/Right to pick one.", "MODE"
    t = normalize_time(v["TIME_ON"]) if v["TIME_ON"] else utcnow().strftime("%H%M")
    if not t:
        return None, "Time should be HHMM (UTC).", "TIME_ON"
    d = normalize_date(v["QSO_DATE"]) if v["QSO_DATE"] else sess.date
    if not d:
        return None, "Date should be YYYY-MM-DD.", "QSO_DATE"
    comment = v["COMMENT"].upper()
    if ref and ref not in comment:
        comment = f"S2S {ref} {comment}".strip()
    qso = {"CALL": call, "QSO_DATE": d, "TIME_ON": t, "BAND": band, "MODE": mode}
    if ref:
        qso["SOTA_REF"] = ref
    if comment:
        qso["COMMENT"] = comment
    return qso, None, None


def load_form(fields, q):
    ref = q.get("SOTA_REF", "")
    d = q.get("QSO_DATE", "")
    vals = {"CALL": q.get("CALL", ""), "SOTA_REF": ref,
            "COMMENT": strip_s2s(q.get("COMMENT", ""), ref),
            "TIME_ON": q.get("TIME_ON", "")[:4], "BAND": q.get("BAND", ""),
            "MODE": q.get("MODE", ""), "QSO_DATE": fmt_date(d) if len(d) == 8 else ""}
    for f in fields:
        f.value = vals[f.key]


def draw_log(win, y0, qsos, sel=None, editing=None):
    h, w = win.getmaxyx()
    head = (f" {'#':>3} {'Date':<5} {'UTC':<6} {'Station':<12} {'Band':<5} "
            f"{'Mode':<6} {'Summit':<12} Comments")
    put(win, y0, 0, head.ljust(w - 1), curses.A_BOLD | curses.A_UNDERLINE)
    rows = h - 2 - y0
    if rows <= 0:
        return
    focus = sel if sel is not None else editing
    if focus is None:
        start = max(0, len(qsos) - rows)
    else:
        start = max(0, min(len(qsos) - rows, focus - rows // 2))
    for r, q in enumerate(qsos[start:start + rows]):
        i = start + r
        d, t = q.get("QSO_DATE", ""), q.get("TIME_ON", "")
        line = (f" {i + 1:>3} {d[4:6]}-{d[6:8]} {t[:2]}:{t[2:4]}Z "
                f"{q.get('CALL', ''):<12} {q.get('BAND', ''):<5} {q.get('MODE', ''):<6} "
                f"{q.get('SOTA_REF', ''):<12} "
                f"{strip_s2s(q.get('COMMENT', ''), q.get('SOTA_REF', ''))}")
        if i == sel:
            put(win, y0 + 1 + r, 0, line.ljust(w - 1), curses.A_REVERSE)
        else:
            put(win, y0 + 1 + r, 0, line, curses.A_BOLD if i == editing else 0)


def save(path, sess, qsos):
    try:
        write_adif(path, sess, qsos)
        return None
    except OSError as e:
        return f"Could not write {path}: {e}"


HELP = " Enter:log  Tab:next  Lt/Rt:cycle  ^U:clear  F3:edit  F4:del last  Esc:quit"
HELP_LIST = " Up/Dn/PgUp/PgDn/Home/End:select  Enter:edit this QSO  F4/Del:delete  Esc:back"
HELP_EDIT = " Enter:save changes  Esc:cancel edit  Tab:next field  ^U:clear"
ENTER = (10, 13, curses.KEY_ENTER)


def qso_sort_key(q):
    return (q.get("QSO_DATE", ""), q.get("TIME_ON", ""))


def log_screen(stdscr, sess, path, qsos, first_msg):
    msg = (first_msg, "ok")
    fields = make_fields(sess)
    F = {f.key: f for f in fields}
    idx = 0
    sel = None        # row highlighted while browsing the list (F3)
    editing = None    # index of the QSO being edited in the form
    stash = None      # form contents to restore after an edit
    top = 3
    status_y = top + len(fields) + 1
    stdscr.timeout(1000)  # wakes once a second so the clock placeholder ticks

    def reset_form(last_hour=None):
        for f in fields:
            if f.key not in ("BAND", "MODE"):  # band + mode stick
                f.value = ""
        if last_hour:  # pre-fill the hour so only minutes need typing
            F["TIME_ON"].value = last_hour

    if qsos:  # resuming or loading: carry the most recent QSO's hour over
        last_t = max(qsos, key=qso_sort_key).get("TIME_ON", "")
        if len(last_t) >= 2:
            F["TIME_ON"].value = last_t[:2]

    while True:
        h, w = stdscr.getmaxyx()
        log_rows = max(1, h - 2 - (status_y + 1))
        try:
            curses.curs_set(0 if sel is not None else 1)
        except curses.error:
            pass
        stdscr.erase()
        put(stdscr, 0, 0,
            f" SOTA Logger   {sess.call} @ {sess.summit}   {fmt_date(sess.date)} UTC".ljust(w - 1),
            curses.A_REVERSE)
        n = len(qsos)
        s2s = sum(1 for q in qsos if q.get("SOTA_REF"))
        if editing is not None:
            put(stdscr, 1, 2, f"EDITING QSO #{editing + 1}", COLORS.get("err", curses.A_BOLD))
        else:
            need = (f"QUALIFIED ({QUALIFY_QSOS}+ QSOs)" if n >= QUALIFY_QSOS
                    else f"{QUALIFY_QSOS - n} more QSO(s) to qualify")
            put(stdscr, 1, 2, f"QSOs: {n}   S2S: {s2s}   Activation: {need}",
                COLORS.get("ok", 0) if n >= QUALIFY_QSOS else 0)
        draw_form(stdscr, fields, -1 if sel is not None else idx, top)
        if msg:
            put(stdscr, status_y, 2, msg[0], COLORS.get(msg[1], 0))
        draw_log(stdscr, status_y + 1, qsos, sel, editing)
        helptext = HELP_LIST if sel is not None else HELP_EDIT if editing is not None else HELP
        put(stdscr, h - 1, 0, helptext.ljust(w - 1), curses.A_REVERSE)
        if sel is None:
            place_cursor(stdscr, fields, idx, top)

        ch = stdscr.getch()
        if ch in (-1, curses.KEY_RESIZE):
            continue
        msg = None

        # ---- browsing the QSO list ----
        if sel is not None:
            last = len(qsos) - 1
            if ch == 27:
                sel = None
            elif ch == curses.KEY_UP:
                sel = max(0, sel - 1)
            elif ch == curses.KEY_DOWN:
                sel = min(last, sel + 1)
            elif ch == curses.KEY_PPAGE:
                sel = max(0, sel - log_rows)
            elif ch == curses.KEY_NPAGE:
                sel = min(last, sel + log_rows)
            elif ch == curses.KEY_HOME:
                sel = 0
            elif ch == curses.KEY_END:
                sel = last
            elif ch in ENTER:
                stash = [f.value for f in fields]
                load_form(fields, qsos[sel])
                editing, sel, idx = sel, None, 0
            elif ch in (curses.KEY_F4, curses.KEY_DC):
                gone = qsos[sel]
                if confirm(stdscr, status_y, f"Delete QSO #{sel + 1} ({gone.get('CALL')})? (y/n)"):
                    qsos.pop(sel)
                    werr = save(path, sess, qsos)
                    msg = (werr, "err") if werr else (f"Deleted {gone.get('CALL')}.", "ok")
                    sel = min(sel, len(qsos) - 1) if qsos else None
            continue

        # ---- the entry form ----
        if ch == 27 and editing is not None:
            for f, val in zip(fields, stash):
                f.value = val
            editing = None
            msg = ("Edit cancelled.", "ok")
        elif ch in (27, curses.KEY_F10):
            if confirm(stdscr, status_y, "Quit? The log is already saved.  (y/n)"):
                return path
        elif ch in (9, curses.KEY_DOWN):
            idx = (idx + 1) % len(fields)
        elif ch in (curses.KEY_BTAB, curses.KEY_UP):
            idx = (idx - 1) % len(fields)
        elif ch in ENTER:
            qso, err, bad = build_qso(fields, sess)
            if err:
                msg, idx = (err, "err"), [f.key for f in fields].index(bad)
            else:
                if editing is not None:
                    old = qsos[editing]  # keep fields we don't manage (FREQ, RST, ...)
                    merged = {k: v for k, v in old.items() if k not in ADIF_ORDER}
                    merged.update(qso)
                    qsos[editing] = merged
                    for f, val in zip(fields, stash):
                        f.value = val
                    editing = None
                    what = f"Updated {qso['CALL']}"
                else:
                    qsos.append(qso)
                    reset_form(last_hour=qso["TIME_ON"][:2])  # carry the hour over
                    what = f"Logged {qso['CALL']}"
                qsos.sort(key=qso_sort_key)  # stable; keeps list chronological
                werr = save(path, sess, qsos)
                msg = (werr, "err") if werr else (f"{what}  ({len(qsos)} total)", "ok")
                idx = 0
        elif ch == curses.KEY_F3:
            if editing is not None:
                msg = ("Finish or cancel the current edit first.", "err")
            elif not qsos:
                msg = ("No QSOs to edit yet.", "err")
            else:
                sel = len(qsos) - 1
        elif ch == curses.KEY_F4:
            if editing is not None:
                msg = ("Finish or cancel the current edit first.", "err")
            elif qsos and confirm(stdscr, status_y, f"Delete last QSO ({qsos[-1].get('CALL')})? (y/n)"):
                gone = qsos.pop()
                werr = save(path, sess, qsos)
                msg = (werr, "err") if werr else (f"Deleted {gone.get('CALL')}.", "ok")
        else:
            edit_field(fields[idx], ch)


def read_last_call(outdir):
    try:
        with open(os.path.join(outdir, ".last_call")) as fh:
            return fh.read().strip().upper()
    except OSError:
        return ""


def run(stdscr, outdir, loaded):
    try:
        curses.curs_set(1)
    except curses.error:
        pass
    stdscr.keypad(True)
    init_colors()
    if loaded:
        sess, qsos, path = loaded
        first = f"Loaded {len(qsos)} QSO(s) from {path} (backup: {path}.bak)"
    else:
        sess = setup_screen(stdscr, read_last_call(outdir))
        if sess is None:
            return None
        try:
            with open(os.path.join(outdir, ".last_call"), "w") as fh:
                fh.write(sess.call)
        except OSError:
            pass
        path = os.path.join(outdir, make_filename(sess))
        qsos = read_adif(path)[1] if os.path.exists(path) else []
        first = (f"Resumed {len(qsos)} QSO(s) from existing file." if qsos
                 else f"Logging to {path}")
    return log_screen(stdscr, sess, path, qsos, first)


def main():
    ap = argparse.ArgumentParser(description="Console logger for SOTA activations (ADIF output).")
    ap.add_argument("-d", "--dir", default=os.path.expanduser("~/sota-logs"),
                    help="directory for ADIF files (default: ~/sota-logs)")
    ap.add_argument("-l", "--load", metavar="FILE.adi",
                    help="re-open a log written by sotalog, to edit its QSOs")
    args = ap.parse_args()

    loaded = None
    if args.load:
        path = os.path.abspath(args.load)
        try:
            sess, qsos = load_session(path)
            shutil.copy2(path, path + ".bak")  # safety copy of the file as it was
        except (OSError, ValueError) as e:
            sys.exit(f"sotalog: cannot load {args.load}: {e}")
        loaded = (sess, qsos, path)
    else:
        os.makedirs(args.dir, exist_ok=True)

    os.environ.setdefault("ESCDELAY", "25")  # make Esc respond immediately
    try:
        path = curses.wrapper(run, args.dir, loaded)
    except KeyboardInterrupt:
        print("Interrupted. Your log was saved after the last change.")
        return
    if path:
        print(f"ADIF log: {path}")


if __name__ == "__main__":
    main()
