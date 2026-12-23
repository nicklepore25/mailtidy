"""Offline tests: a fake Gmail (IMAP) and a fake Claude. Run: uv run --with anthropic --with pytest pytest tests"""
import datetime as dt
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mailtidy", ROOT / "mailtidy.py")
mt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mt)

NOW = dt.datetime.now(dt.timezone.utc)


def hdr(frm, subject, days_ago, unsub=None, post=None):
    d = (NOW - dt.timedelta(days=days_ago)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    h = "From: %s\r\nSubject: %s\r\nDate: %s\r\n" % (frm, subject, d)
    if unsub:
        h += "List-Unsubscribe: %s\r\n" % unsub
    if post:
        h += "List-Unsubscribe-Post: %s\r\n" % post
    return (h + "\r\n").encode()


class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL for mailtidy, backed by a dict of messages."""

    def __init__(self, messages, sent_to):
        self.msgs = messages            # uid -> dict(folder labels, flags, header bytes, category, msgid)
        self.sent_to = sent_to
        self.folder = None
        self.created = []
        self.calls = []

    def login(self, a, p): return "OK", [b"ok"]
    def logout(self): return "BYE", []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                      b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"',
                      b'(\\Trash \\HasNoChildren) "/" "[Gmail]/Trash"',
                      b'(\\Sent \\HasNoChildren) "/" "[Gmail]/Sent Mail"'] + \
            [('(\\HasNoChildren) "/" "%s"' % l).encode() for l in self.labels()]

    def select(self, mailbox="INBOX", readonly=False):
        self.folder, self.readonly = mailbox.strip('"'), readonly
        return "OK", [b"1"]

    def __getattr__(self, name):
        # Anything mailtidy calls must exist on the real imaplib class too.
        if not hasattr(mt.imaplib.IMAP4, name):
            raise AttributeError("real imaplib has no %r" % name)
        raise AttributeError("fake IMAP doesn't implement %r" % name)
    def create(self, f):
        f = f.strip('"')
        if any(x.lower() == f.lower() for x in self.labels() + getattr(self, "hidden", [])):
            return "NO", [b"[ALREADYEXISTS] Folder name conflicts with existing folder name. (Failure)"]
        self.created.append(f)
        return "OK", [b""]

    def labels(self):
        return ["Family"] + getattr(self, "existing", []) + self.created

    def getquotaroot(self, mailbox):
        return "OK", [[b'"INBOX" ""'], [b'"" (STORAGE 14500000 15000000)']]

    def expunge(self):
        assert self.folder == "[Gmail]/Trash" and not self.readonly, "expunge only ever in Trash"
        gone = [u for u, m in self.msgs.items() if m["trash"] and "\\Deleted" in m["flags"]]
        for u in gone:
            del self.msgs[u]
        self.expunged = getattr(self, "expunged", []) + gone
        return "OK", [b""]

    def _in_folder(self):
        if self.folder == "[Gmail]/Sent Mail":
            return list(range(1, len(self.sent_to) + 1))
        if self.folder == "[Gmail]/Trash":
            return [u for u, m in self.msgs.items() if m["trash"]]
        return [u for u, m in self.msgs.items() if not m["trash"]]

    def uid(self, cmd, *args):
        self.calls.append((cmd,) + args)
        cmd = cmd.upper()
        assert cmd in mt.imaplib.Commands, "real imaplib rejects UID %s" % cmd
        if cmd in ("COPY", "MOVE", "STORE"):
            assert not getattr(self, "readonly", False), "%s while the folder is open read-only" % cmd
        if cmd == "SEARCH":
            if args[0] == "ALL":
                return "OK", [" ".join(map(str, self._in_folder())).encode()]
            if args[0] == "X-GM-RAW":
                q = args[1].strip('"')
                if q.startswith("category:"):
                    hits = [u for u in self._in_folder() if self.msgs[u]["category"] == q.split(":")[1]]
                elif q.startswith("larger:"):
                    mb = int(q[7:-1])
                    hits = [u for u in self._in_folder() if self.msgs[u].get("size", 2048) >= mb * 1e6]
                elif q == "in:inbox":
                    hits = [u for u in self._in_folder() if "\\Inbox" in self.msgs[u]["labels"]]
                else:
                    hits = []
                return "OK", [" ".join(map(str, hits)).encode()]
            if args[0] == "X-GM-MSGID":
                hits = [u for u in self._in_folder() if str(self.msgs[u]["msgid"]) == args[1]]
                return "OK", [" ".join(map(str, hits)).encode()]
        if cmd == "FETCH":
            uids = self._expand(args[0])
            out = []
            for u in uids:
                if self.folder == "[Gmail]/Sent Mail":
                    out.append((b"%d (UID %d BODY[HEADER.FIELDS (TO CC)] {10}" % (u, u),
                                ("To: %s\r\n\r\n" % self.sent_to[u - 1]).encode()))
                    out.append(b")")
                    continue
                m = self.msgs[u]
                labels = " ".join('"%s"' % l if " " in l else l for l in m["labels"])
                meta = ("%d (X-GM-MSGID %d X-GM-LABELS (%s) UID %d FLAGS (%s) RFC822.SIZE %d BODY[HEADER.FIELDS (FROM)] {99}"
                        % (u, m["msgid"], labels, u, " ".join(m["flags"]), m.get("size", 2048))).encode()
                out.append((meta, m["hdr"]))
                out.append(b")")
            return "OK", out
        if cmd == "COPY":
            if args[1].strip('"') not in self.labels():
                return "NO", [b"[TRYCREATE] No folder %s (Failure)" % args[1].strip('"').encode()]
            for u in self._expand(args[0]):
                self.msgs[u]["labels"].add(args[1].strip('"'))
            return "OK", [b""]
        if cmd == "MOVE":
            dest = args[1].strip('"')
            for u in self._expand(args[0]):
                self.msgs[u]["trash"] = dest == "[Gmail]/Trash"
                if dest == "INBOX":
                    self.msgs[u]["labels"].add("\\Inbox")
            return "OK", [b""]
        if cmd == "STORE" and "FLAGS" in args[1]:
            for u in self._expand(args[0]):
                self.msgs[u]["flags"].append("\\Deleted")
            return "OK", [b""]
        if cmd == "STORE":
            op, labels = args[1][0], re.findall(r'"([^"]+)"|(\\?\w+)', args[2])
            labels = {a or b for a, b in labels}
            for u in self._expand(args[0]):
                if op == "+":
                    self.msgs[u]["labels"] |= labels
                else:
                    self.msgs[u]["labels"] -= labels
            return "OK", [b""]
        raise AssertionError("unexpected %s" % cmd)

    @staticmethod
    def _expand(s):
        out = []
        for part in s.split(","):
            a, _, b = part.partition(":")
            out += list(range(int(a), int(b or a) + 1))
        return out


def mailbox():
    msgs, uid = {}, 0

    def add(frm, subj, days, cat=None, inbox=True, starred=False, labels=(), unsub=None, post=None, size=2048):
        nonlocal uid
        uid += 1
        msgs[uid] = {"hdr": hdr(frm, subj, days, unsub, post), "category": cat, "msgid": 9000 + uid,
                     "labels": ({"\\Inbox"} if inbox else set()) | set(labels),
                     "flags": (["\\Seen"] if days > 3 else []) + (["\\Flagged"] if starred else []), "trash": False,
                     "size": size}

    for d in range(40):                                            # pure promo noise
        add("Deals Daily <deals@shop.example>", "50%% off day %d" % d, d * 3, "promotions",
            unsub="<https://shop.example/u?1>", post="List-Unsubscribe=One-Click")
    add("Deals Daily <deals@shop.example>", "saved this one", 200, "promotions", starred=True)
    add("Deals Daily <deals@shop.example>", "she filed this", 220, "promotions", labels=["Family"])
    for d in range(12):                                            # bank: must be kept or filed
        add("Big Bank <alerts@bank.example>", "Your statement is ready", d * 30, "updates")
    for d in range(6):                                             # a person she writes to
        add("Aunt Jo <jo@gmail.com>", "pictures", d * 10)
    for d in range(5):                                             # promo from a sender Claude keeps
        add("Local Bakery <hi@bakery.example>", "new pies", 40 + d, "promotions")
    for d in range(4):                                             # store mailing Primary, Claude silent
        add("Shoe Store <news@shoes.example>", "new arrivals", d * 7, None,
            unsub="<mailto:leave@shoes.example?subject=unsubscribe>")
    for d in range(3):                                             # unreviewed small promos (sweep)
        add("Rare Store <r%d@rare.example>" % d, "sale", 60, "promotions")
    for d in range(3):                                             # big video newsletters
        add("Video Weekly <v@video.example>", "big clip %d" % d, 400 + d, "updates", size=30_000_000)
    add("Aunt Jo <jo@gmail.com>", "family videos", 700, size=80_000_000)   # big but from a person
    add("Scanner <scan@office.example>", "scan", 900, size=9_000_000, starred=True)  # big but starred
    return msgs


class FakeClaude:
    def __init__(self):
        self.prompts = []

    def __call__(self, client, prompt, schema, max_tokens=16000):
        self.prompts.append(prompt)
        if "reply" in schema["properties"]:
            return self.edit(prompt), 0, 0
        if "folders" in schema["properties"]:
            return {"folders": ["Bills & Banking", "Shopping/Orders", "Newsletters"]}, 1000, 100
        ids = {json.loads(l)["from"]: json.loads(l)["id"] for l in prompt.splitlines() if l.startswith("{")}
        out = []
        for frm, i in ids.items():
            if "deals@" in frm:
                out.append(dict(id=i, action="trash_all", folder="", unsubscribe=True, reason="marketing"))
            elif "bank" in frm:
                out.append(dict(id=i, action="file", folder="Bills and Banking", unsubscribe=False, reason="statements"))
            elif "bakery" in frm:
                out.append(dict(id=i, action="keep", folder="", unsubscribe=False, reason="she likes it"))
        return {"decisions": out}, 2000, 300

    def edit(self, prompt):
        request = re.search(r'typed this request:\s+"(.*)"', prompt).group(1)
        rows = [json.loads(l) for l in prompt.splitlines() if l.startswith('{"id"')]
        find = lambda word: next(r["id"] for r in rows if word in r["from"].lower())
        if "bakery" in request:
            return {"reply": "Done, the bakery goes to Trash.",
                    "changes": [dict(id=find("bakery"), action="trash_all", folder="", unsubscribe=False)]}
        if "coupons" in request:
            return {"reply": "Moved Deals Daily into Coupons and kept the unsubscribe.",
                    "changes": [dict(id=find("deals"), action="file", folder="Coupons & Codes", unsubscribe=True)]}
        return {"reply": "No changes.", "changes": []}


@pytest.fixture
def env(monkeypatch, tmp_path):
    msgs = mailbox()
    fake = FakeIMAP(msgs, sent_to=["Aunt Jo <jo@gmail.com>"])
    monkeypatch.setattr(mt.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    monkeypatch.setattr(mt, "RUNS", tmp_path / "runs")
    claude = FakeClaude()
    monkeypatch.setattr(mt, "claude_json", claude)
    posted = []
    monkeypatch.setattr(mt.urllib.request, "urlopen", lambda req, timeout=0: posted.append(req.full_url) or _Resp())
    monkeypatch.setattr(mt, "send_unsub_email", lambda g, mailto: posted.append(mailto))
    monkeypatch.setattr(mt, "HOME", tmp_path)
    return fake, msgs, claude, posted


class _Resp:
    def read(self, n=0): return b""


def run_plan(fake):
    g = mt.Gmail("mom@gmail.com", "x" * 16)
    scanned, people = mt.scan(g, 60000)
    senders = mt.summarize_senders(scanned, people, g.address)
    plan, folders, cost, reviewed = mt.plan_with_claude(object(), senders)
    return g, scanned, people, plan, folders, reviewed


def test_helpers():
    assert mt.uid_set([5, 1, 2, 3, 9]) == "1:3,5,9"
    assert mt.clean_folder("Bills & Banking") == "Bills and Banking"
    assert mt.clean_folder("Shopping/Orders") == "Shopping Orders"
    assert mt.parse_labels(b'(X-GM-LABELS ("Big Folder" \\Inbox Family) UID 3') == ["Big Folder", "\\Inbox", "Family"]


def test_people_are_protected_and_never_sent_to_claude(env):
    fake, msgs, claude, _ = env
    g, scanned, people, plan, folders, reviewed = run_plan(fake)
    assert "jo@gmail.com" in people
    assert not any("jo@gmail.com" in p for p in claude.prompts)
    assert "jo@gmail.com" not in {p["sender"]["addr"] for p in plan}


def test_only_headers_reach_claude(env):
    fake, msgs, claude, _ = env
    run_plan(fake)
    sent = "\n".join(claude.prompts)
    assert "Your statement is ready" in sent          # subjects yes
    assert "List-Unsubscribe" not in sent             # raw headers no


def test_full_run_then_undo(env, monkeypatch):
    fake, msgs, claude, posted = env
    g, scanned, people, plan, folders, reviewed = run_plan(fake)
    assert folders == ["Bills and Banking", "Shopping Orders", "Newsletters"]

    cutoff = NOW - dt.timedelta(days=30)
    promo = [m["uid"] for m in scanned.values() if m["category"] == "promotions" and not m["starred"]
             and not m["user_labels"] and m["addr"] not in people and m["addr"] not in reviewed
             and m["date"] < cutoff]
    # accept all 3 sections; tabs: Promotions 'old', don't include Claude-important, skip Updates
    answers = iter(["", "", "", "old", "n", ""])
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(answers))
    senders = mt.summarize_senders(scanned, people, g.address)
    trash, files, unsub, promo = mt.review(plan, scanned, promo, senders, reviewed)
    important = {p["sender"]["addr"] for p in plan if p["action"] in ("keep", "file")}
    promo = mt.review_tabs(g, scanned, people, important, {m["uid"] for p in trash for m in p["targets"]})
    mt.apply(g, trash, files, unsub, promo, scanned)

    by = lambda s: [m for m in msgs.values() if s in m["hdr"].decode()]
    deals = by("deals@")
    assert sum(m["trash"] for m in deals) == 40                    # all noise trashed
    assert not next(m for m in deals if "\\Flagged" in m["flags"])["trash"]   # starred kept
    assert not next(m for m in deals if "Family" in m["labels"])["trash"]      # her own label kept
    bank = by("bank.example")
    assert all("Bills and Banking" in m["labels"] and "\\Inbox" not in m["labels"] and not m["trash"] for m in bank)
    assert not any(m["trash"] for m in by("jo@gmail.com"))         # person untouched
    assert not any(m["trash"] for m in by("bakery"))               # Claude said keep: tab clear skips it
    assert all(m["trash"] for m in by("rare.example"))             # old Promotions cleared
    assert posted == ["https://shop.example/u?1"]                  # one-click; shoe store has no promo tag
    assert [p["sender"]["addr"] for p in unsub] == ["deals@shop.example"]
    assert "Bills and Banking" in fake.created
    assert not any(c[0].upper() == "EXPUNGE" for c in fake.calls)  # nothing permanently deleted

    mt.undo(mt.Gmail("mom@gmail.com", "x" * 16))
    assert not any(m["trash"] for m in msgs.values())
    assert all("\\Inbox" in m["labels"] and "Bills and Banking" not in m["labels"] for m in bank)


def test_declining_changes_nothing(env, monkeypatch):
    fake, msgs, claude, _ = env
    before = json.dumps({u: sorted(m["labels"]) + [m["trash"]] for u, m in msgs.items()})
    monkeypatch.setattr(mt, "claude_client", lambda: object())
    # address, folders?, 3 sections, tabs (Promotions, Updates), storage, "Go ahead?" no
    answers = iter(["mom@gmail.com", "y", "", "", "", "", "", "", "n"])
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(answers))
    monkeypatch.setattr(mt, "keychain_get", lambda *a: "x" * 16)
    monkeypatch.setattr(mt, "read_line", lambda p: "")
    mt.main([])
    after = json.dumps({u: sorted(m["labels"]) + [m["trash"]] for u, m in msgs.items()})
    assert before == after
    assert not any(c[0].upper() in ("MOVE", "COPY", "STORE") for c in fake.calls)


def test_bulk_list_catches_promo_senders_claude_skipped(env):
    fake, msgs, claude, _ = env
    for u in [u for u, m in msgs.items() if b"shoes.example" in m["hdr"]]:
        msgs[u]["category"] = "promotions"
    g, scanned, people, plan, folders, reviewed = run_plan(fake)
    senders = mt.summarize_senders(scanned, people, g.address)
    claude_picks = [p for p in plan if p["unsubscribe"]]
    rows = mt.bulk_unsubscribe_list(claude_picks, senders, reviewed - {"news@shoes.example"})
    addrs = [p["sender"]["addr"] for p in rows]
    assert "news@shoes.example" in addrs and "deals@shop.example" in addrs
    assert "jo@gmail.com" not in addrs and "alerts@bank.example" not in addrs
    assert rows == sorted(rows, key=lambda p: (-p["sender"]["primary_per_month"], -p["sender"]["per_month"]))
    mt.save_unsub_list(rows)
    assert "news@shoes.example" in next(mt.HOME.glob("unsubscribe-list-*.txt")).read_text()


def test_mailto_unsubscribe_path(env, monkeypatch):
    fake, msgs, claude, posted = env
    g = mt.Gmail("mom@gmail.com", "x" * 16)
    scanned, people = mt.scan(g, 60000)
    senders = {s["addr"]: s for s in mt.summarize_senders(scanned, people, g.address)}
    ok, manual = mt.unsubscribe(g, [{"sender": senders["news@shoes.example"]}], scanned)
    assert ok == ["Shoe Store"] and posted == ["mailto:leave@shoes.example?subject=unsubscribe"]


def test_every_imap_method_used_exists_in_real_imaplib():
    import ast
    tree = ast.parse((ROOT / "mailtidy.py").read_text())
    used = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Attribute)
            and n.func.value.attr == "m"}
    missing = [u for u in used if not hasattr(mt.imaplib.IMAP4, u)]
    assert used and not missing, missing


def test_storage_mode_trashes_big_mail_and_purges_only_after_DELETE(env, monkeypatch):
    fake, msgs, claude, _ = env
    monkeypatch.setattr(mt, "keychain_get", lambda *a: "x" * 16)
    monkeypatch.setattr(mt, "claude_client", lambda: pytest.fail("storage mode must not call Claude"))
    # address, tabs: skip Promotions + Updates, heavy senders: Enter (all), Go ahead: y, purge: DELETE
    answers = iter(["mom@gmail.com", "", "", "", "y", "DELETE"])
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(answers))
    out = []
    monkeypatch.setattr(mt, "say", lambda *a: out.append(" ".join(map(str, a))))
    mt.main(["storage"])
    text = "\n".join(out)
    assert "Google storage: 14.8 GB of 15.4 GB used" in text
    assert "family videos" not in text                              # person's mail never offered
    left = {m["hdr"].decode().split("Subject: ")[1].split("\r")[0] for m in msgs.values()}
    assert not any(x.startswith("big clip") for x in left)          # purged
    assert "family videos" in left and "scan" in left               # person + starred kept
    assert len(fake.expunged) == 3
    assert all(m["trash"] is False for m in msgs.values())          # nothing else touched


def test_purge_skipped_unless_DELETE_typed(env, monkeypatch):
    fake, msgs, claude, _ = env
    monkeypatch.setattr(mt, "keychain_get", lambda *a: "x" * 16)
    answers = iter(["mom@gmail.com", "", "", "", "y", "delete"])     # lowercase doesn't count
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(answers))
    mt.main(["storage"])
    assert not getattr(fake, "expunged", [])
    assert sum(m["trash"] for m in msgs.values()) == 3              # still recoverable in Trash


def plan_and_review(env, monkeypatch, answers):
    fake, msgs, claude, posted = env
    g, scanned, people, plan, folders, reviewed = run_plan(fake)
    senders = mt.summarize_senders(scanned, people, g.address)
    it = iter(answers)
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(it))
    out = []
    monkeypatch.setattr(mt, "say", lambda *a: out.append(" ".join(map(str, a))))
    res = mt.review(plan, scanned, [], senders, reviewed, client=object(), folders=folders)
    return res, "\n".join(out)


def test_plain_english_request_reshows_section_with_change(env, monkeypatch):
    # trash section: ask for the bakery too, then Enter; file: Enter; unsub: Enter
    (trash, files, unsub, promo), text = plan_and_review(env, monkeypatch,
                                                         ["please also delete the bakery stuff", "", "", ""])
    assert "Done, the bakery goes to Trash." in text
    assert {p["sender"]["addr"] for p in trash} == {"deals@shop.example", "hi@bakery.example"}
    assert text.count("1. Move to Trash") == 2                      # shown again after the edit


def test_request_in_later_section_counts_as_approval(env, monkeypatch):
    # trash: Enter; file: Enter; unsub: move Deals to a folder instead, then Enter
    (trash, files, unsub, promo), text = plan_and_review(env, monkeypatch,
                                                         ["", "", "put deals in a coupons folder", ""])
    assert "Added to Folders: Deals Daily" in text
    assert "deals@shop.example" not in {p["sender"]["addr"] for p in trash}
    deals = next(p for p in files if p["sender"]["addr"] == "deals@shop.example")
    assert deals["folder"] == "Coupons and Codes"
    assert "deals@shop.example" in {p["sender"]["addr"] for p in unsub}


def test_numbers_still_skip(env, monkeypatch):
    (trash, files, unsub, promo), text = plan_and_review(env, monkeypatch, ["1", "", ""])
    assert trash == []


def test_work_domains_are_protected_but_webmail_is_not():
    p = mt.Protected(["agent@talent.example", "assistant@talent.example", "pal@gmail.com", "x@gmail.com",
                      "one@solo.example"])
    assert "newperson@talent.example" in p            # two people there -> whole domain
    assert "stranger@gmail.com" not in p               # webmail never protects a whole domain
    assert "other@solo.example" not in p               # only one person there
    assert "one@solo.example" in p and "PAL@gmail.com" in p


def test_owner_note_reaches_claude_and_extra_paste_is_dropped(env, monkeypatch):
    fake, msgs, claude, _ = env
    lines = iter(["I'm an actor and filmmaker.", "Never delete anything about auditions.", ""])
    monkeypatch.setattr(mt, "read_line", lambda p: next(lines))
    monkeypatch.setattr(mt, "ask", lambda *a, **k: "n")      # don't save
    mt.ask_owner_note()
    assert mt.OWNER_NOTE == "I'm an actor and filmmaker. Never delete anything about auditions."
    sp = mt.system_prompt()
    assert "<owner_note>" in sp and "auditions" in sp
    assert not (mt.HOME / "about-me.txt").exists()
    mt.OWNER_NOTE = ""
    assert "<owner_note>" not in mt.system_prompt()


def test_cleanup_only_makes_no_folders(env, monkeypatch):
    fake, msgs, claude, _ = env
    g = mt.Gmail("mom@gmail.com", "x" * 16)
    scanned, people = mt.scan(g, 60000)
    senders = mt.summarize_senders(scanned, people, g.address)
    plan, folders, cost, reviewed = mt.plan_with_claude(object(), senders, use_folders=False)
    assert folders == [] and not any("folders" in p and "Propose" in p for p in claude.prompts)
    assert all(p["action"] != "file" for p in plan)                  # bank's "file" became keep
    it = iter(["put deals in a coupons folder", "", ""])             # trash: ask for a folder anyway
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(it))
    out = []
    monkeypatch.setattr(mt, "say", lambda *a: out.append(" ".join(map(str, a))))
    trash, files, unsub, promo = mt.review(plan, scanned, [], senders, reviewed, object(), folders, use_folders=False)
    assert files == [] and fake.created == []
    assert not any("File into folders" in line for line in out)


def test_existing_label_with_other_case_is_reused_and_hidden_label_is_skipped(env, monkeypatch):
    fake, msgs, claude, _ = env
    fake.existing = ["bills and banking"]            # she already has it, lowercase
    fake.hidden = ["Coupons and Codes"]              # exists in Gmail but hidden from IMAP
    g, scanned, people, plan, folders, reviewed = run_plan(fake)
    senders = mt.summarize_senders(scanned, people, g.address)
    for p in plan:
        if p["sender"]["addr"] == "deals@shop.example":
            p.update(action="file", folder="Coupons and Codes")
    it = iter(["", "", "", ""])
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(it))
    out = []
    monkeypatch.setattr(mt, "say", lambda *a: out.append(" ".join(map(str, a))))
    trash, files, unsub, promo = mt.review(plan, scanned, [], senders, reviewed, object(), folders + ["Coupons and Codes"])
    path = mt.apply(g, trash, files, [], [], scanned)
    bank = [m for m in msgs.values() if b"bank.example" in m["hdr"]]
    assert all("bills and banking" in m["labels"] for m in bank)          # reused, not duplicated
    assert "Bills and Banking" not in fake.created
    deals = [m for m in msgs.values() if b"deals@" in m["hdr"]]
    assert not any("Coupons and Codes" in m["labels"] for m in deals)       # skipped, left alone
    assert all("\\Inbox" in m["labels"] for m in deals if not m["trash"])
    text = "\n".join(out)
    assert "Skipped the Coupons and Codes folder" in text and "Show in IMAP" in text
    assert "Filed 12 emails into 1 folders." in text
    log = json.loads(path.read_text())
    assert list(log["filed"]) == ["bills and banking"]                     # undo uses the real name


def test_clear_whole_tabs(env, monkeypatch):
    fake, msgs, claude, _ = env
    old = dict(msgs)                                      # very old Social mail gets the lowest UIDs,
    msgs.clear()                                          # like the oldest mail in a real mailbox
    for d in range(30):
        msgs[d + 1] = {"hdr": hdr("Social Site <n@social.example>", "you have a notification", 2000 + d), "category": "social",
                       "msgid": 7000 + d, "labels": {"\\Inbox"}, "flags": ["\\Seen"], "trash": False, "size": 4000}
    for u, m in old.items():
        msgs[u + 100] = m
    g = mt.Gmail("mom@gmail.com", "x" * 16)
    scanned, people = mt.scan(g, 40)                     # only the newest 40 get scanned up front
    assert not any(b"social.example" in msgs[u]["hdr"] for u in scanned)
    important = {"alerts@bank.example", "hi@bakery.example"}
    # Promotions: all + include important (bakery); Social: all; Updates: all, but not the bank
    answers = iter(["all", "y", "all", "all", "n"])
    monkeypatch.setattr(mt, "ask", lambda *a, **k: next(answers))
    chosen = set(mt.review_tabs(g, scanned, people, important, set()))
    by = lambda dom: {u for u, m in msgs.items() if dom.encode() in m["hdr"]}
    assert by("social.example") <= chosen                 # old mail fetched and included
    assert by("bakery") <= chosen                         # opted in
    assert not (by("bank.example") & chosen)              # important, not opted in
    assert not (by("jo@gmail.com") & chosen)              # a person: never
    starred = {u for u, m in msgs.items() if "\\Flagged" in m["flags"]}
    labeled = {u for u, m in msgs.items() if "Family" in m["labels"]}
    assert not (chosen & (starred | labeled))
    primary = {u for u, m in msgs.items() if m["category"] is None}
    assert not (chosen & primary)                         # Primary never offered


def test_skipping_tabs_reads_nothing_extra(env, monkeypatch):
    fake, msgs, claude, _ = env
    g = mt.Gmail("mom@gmail.com", "x" * 16)
    scanned, people = mt.scan(g, 10)
    fetches = sum(1 for c in fake.calls if c[0] == "FETCH")
    monkeypatch.setattr(mt, "ask", lambda *a, **k: "")
    assert mt.review_tabs(g, scanned, people, set(), set()) == []
    assert sum(1 for c in fake.calls if c[0] == "FETCH") == fetches
