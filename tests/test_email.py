"""Email: settings, the recipients allow-list, the message and the routes (no real mail server)."""
import io
import smtplib

import pytest

from app.services import emailer
from app.services.emailer import EmailError, EmailSettings, parse_recipients, pick, send


@pytest.fixture(autouse=True)
def _no_log(monkeypatch):
    monkeypatch.setattr(emailer, "_log", lambda line: None)     # tests never write logs/email.log


class FakeSMTP:
    sent = []

    def __init__(self, host, port, **kw):
        self.host, self.port, self.calls = host, port, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **kw):
        self.calls.append("starttls")

    def login(self, user, pw):
        if pw == "wrong":
            raise smtplib.SMTPAuthenticationError(535, b"no")
        self.calls.append(("login", user))

    def send_message(self, msg):
        FakeSMTP.sent.append((self, msg))


def _settings(**kw):
    base = dict(enabled=True, smtp_host="smtp.test", smtp_port=587, security="starttls", username="u@test.com",
                password="pw", from_address="reports@test.com", recipients=parse_recipients("Alex <alex@test.com>, ops@test.com"))
    base.update(kw)
    return EmailSettings(**base)


def test_parse_recipients_skips_bad_and_repeated():
    r = parse_recipients("Alex <alex@test.com>, ops@test.com,\n  bad-address, ALEX@test.com, Ops Two <ops2@test.com>")
    assert [x.address for x in r] == ["alex@test.com", "ops@test.com", "ops2@test.com"]
    assert r[0].name == "Alex"


def test_only_listed_recipients_can_be_chosen():
    s = _settings()
    assert [r.address for r in pick(s, ["ALEX@test.com"])] == ["alex@test.com"]
    with pytest.raises(EmailError):
        pick(s, ["someone@else.com"])
    with pytest.raises(EmailError):
        pick(s, [])


def test_send_builds_the_message_with_the_attachment():
    FakeSMTP.sent.clear()
    s = _settings()
    mid = send(s, pick(s, ["alex@test.com"]), "AHU1 trends", "body", [("AHU1_trends.docx", b"PK\x03\x04data")], smtp_factory=FakeSMTP)
    conn, msg = FakeSMTP.sent[0]
    assert conn.calls[0] == "starttls" and conn.calls[1] == ("login", "u@test.com")
    assert msg["Subject"] == "[Titanium Analytics] AHU1 trends" and "alex@test.com" in msg["To"] and msg["Message-ID"] == mid
    assert msg["Date"]
    att = [p for p in msg.iter_attachments()]
    assert att[0].get_filename() == "AHU1_trends.docx" and att[0].get_content() == b"PK\x03\x04data"


def test_send_refuses_too_large_and_reports_sign_in_errors():
    s = _settings(max_attachment_mb=0.001)
    with pytest.raises(EmailError, match="MB"):
        send(s, s.recipients, "x", "y", [("big.bin", b"0" * 5000)], smtp_factory=FakeSMTP)
    s = _settings(password="wrong")
    with pytest.raises(EmailError, match="sign-in"):
        send(s, s.recipients, "x", "y", [("a.txt", b"a")], smtp_factory=FakeSMTP)
    with pytest.raises(EmailError, match="switched off"):
        send(_settings(enabled=False), [], "x", "y", [], smtp_factory=FakeSMTP)


def test_routes(monkeypatch):
    from app import create_app
    from app.routes import ai_report as ar
    app = create_app(); c = app.test_client()
    monkeypatch.setattr("app.routes.email.load_email_settings", lambda: _settings())
    calls = []
    monkeypatch.setattr("app.routes.email.send", lambda s, to, subj, body, att, cc=None: calls.append((to, subj, att, cc)) or "<id@test>")
    st = c.get("/api/email/status").get_json()
    assert st["configured"] and [r["address"] for r in st["recipients"]] == ["alex@test.com", "ops@test.com"] and "password" not in str(st)
    token = ar._store(b"PK\x03\x04report", "AHU1_evaluation_20250201-20261008.docx")
    r = c.post("/api/email/send", json={"token": token, "recipients": ["ops@test.com"], "note": "hi"})
    assert r.status_code == 200 and calls[-1][2][0][0] == "AHU1_evaluation_20250201-20261008.docx"
    r = c.post("/api/email/send", json={"token": token, "recipients": ["x@evil.com"]})
    assert r.status_code == 400
    r = c.post("/api/email/send-file", data={"file": (io.BytesIO(b"\x89PNG"), "chart view.png"), "recipients": '["alex@test.com"]'},
               content_type="multipart/form-data")
    assert r.status_code == 200 and calls[-1][2][0] == ("chart view.png", b"\x89PNG")
    assert c.post("/api/email/send", json={"token": "0" * 16 + ".docx", "recipients": ["alex@test.com"]}).status_code == 404


def test_settings_read_from_ini_long_names(tmp_path, monkeypatch):
    shared = tmp_path / "config.ini"; local = tmp_path / "config.local.ini"
    shared.write_text("[email]\nenabled = true\nsmtp_host = smtp.office365.com\nfrom_address = r@x.com\nrecipients = A <a@x.com>,\n  b@x.com\n")
    local.write_text("[email]\nusername = r@x.com\npassword = secret123\n")
    monkeypatch.setattr("app.server_settings.ini_paths", lambda: (shared, local))
    monkeypatch.delenv("APP_SMTP_PASSWORD", raising=False)
    s = emailer.load_email_settings()
    assert s.configured and s.password == "secret123" and [r.address for r in s.recipients] == ["a@x.com", "b@x.com"]
    assert "secret123" not in str(s.public_status())


def test_settings_with_the_short_key_names(tmp_path, monkeypatch):
    shared = tmp_path / "config.ini"; local = tmp_path / "config.local.ini"
    shared.write_text("[email]\nenabled = false\nsmtp_port = 587\nsecurity =\nto_email =\n")
    local.write_text("[email]\nenabled = true\nsmtp_server = host23.name.am\nsmtp_port = 587\nsmtp_user = info@amh.test\n"
                     "smtp_password = pw1\nfrom_email = info@amh.test\n"
                     ";to_email = a@x.com,b@x.com\nto_email = ablake@outlook.test\n")
    monkeypatch.setattr("app.server_settings.ini_paths", lambda: (shared, local))
    monkeypatch.delenv("APP_SMTP_PASSWORD", raising=False)
    s = emailer.load_email_settings()
    assert s.configured and s.smtp_host == "host23.name.am" and s.security == "starttls"
    assert s.username == "info@amh.test" and s.password == "pw1" and s.from_address == "info@amh.test"
    assert [r.address for r in s.recipients] == ["ablake@outlook.test"]
    local.write_text(local.read_text().replace("smtp_port = 587", "smtp_port = 465"))
    shared.write_text("[email]\nenabled = false\n")
    assert emailer.load_email_settings().security == "ssl"


def test_cc_allow_list_and_message():
    s = _settings(cc=parse_recipients("Boss <boss@test.com>, ops@test.com"))
    assert [r.address for r in s.allowed()] == ["alex@test.com", "ops@test.com", "boss@test.com"]
    st = s.public_status()
    assert {r["address"]: r["default"] for r in st["recipients"]} == {"alex@test.com": "to", "ops@test.com": "cc", "boss@test.com": "cc"}
    to, cc = emailer.pick_to_cc(s, ["boss@test.com", "alex@test.com"], ["alex@test.com", "ops@test.com"])
    assert [r.address for r in to] == ["boss@test.com", "alex@test.com"] and [r.address for r in cc] == ["ops@test.com"]
    with pytest.raises(EmailError):
        emailer.pick_to_cc(s, ["alex@test.com"], ["x@evil.com"])          # CC is checked against the list too
    with pytest.raises(EmailError):
        emailer.pick_to_cc(s, [], ["ops@test.com"])                       # CC alone is not enough
    FakeSMTP.sent.clear()
    send(s, to, "x", "y", [("a.txt", b"a")], smtp_factory=FakeSMTP, cc=cc)
    msg = FakeSMTP.sent[0][1]
    assert "boss@test.com" in msg["To"] and msg["Cc"] == "ops@test.com"
    FakeSMTP.sent.clear()
    send(s, to, "x", "y", [("a.txt", b"a")], smtp_factory=FakeSMTP)
    assert FakeSMTP.sent[0][1]["Cc"] is None


def test_cc_route_and_ini(tmp_path, monkeypatch):
    from app import create_app
    from app.routes import ai_report as ar
    shared = tmp_path / "config.ini"; local = tmp_path / "config.local.ini"
    shared.write_text("[email]\nenabled = false\ncc_email =\n")
    local.write_text("[email]\nenabled = true\nsmtp_server = mail.test\nfrom_email = r@x.com\nto_email = a@x.com, b@x.com\ncc_email = Boss <boss@x.com>\n")
    monkeypatch.setattr("app.server_settings.ini_paths", lambda: (shared, local))
    assert [r.address for r in emailer.load_email_settings().cc] == ["boss@x.com"]
    c = create_app().test_client()
    calls = []
    monkeypatch.setattr("app.routes.email.send", lambda s, to, subj, body, att, cc=None: calls.append((to, cc)) or "<id@test>")
    token = ar._store(b"PK\x03\x04report", "AHU1_trends.docx")
    d = c.post("/api/email/send", json={"token": token, "recipients": ["a@x.com"], "cc": ["boss@x.com", "b@x.com"]}).get_json()
    assert d["cc"] == ["Boss <boss@x.com>", "b@x.com"] and [r.address for r in calls[-1][1]] == ["boss@x.com", "b@x.com"]
    r = c.post("/api/email/send-file", data={"file": (io.BytesIO(b"x"), "a.png"), "recipients": '["a@x.com"]', "cc": '["boss@x.com"]'},
               content_type="multipart/form-data")
    assert r.status_code == 200 and [x.address for x in calls[-1][1]] == ["boss@x.com"]
    assert c.post("/api/email/send", json={"token": token, "recipients": ["a@x.com"], "cc": ["x@evil.com"]}).status_code == 400


def test_typed_recipients_only_when_allowed():
    s = _settings()
    with pytest.raises(EmailError, match="recipients list"):
        pick(s, ["new@other.com"])                                        # off by default
    s = _settings(allow_typed=True)
    to, cc = emailer.pick_to_cc(s, ["alex@test.com", "New@Other.com"], ["cc@else.org"])
    assert [r.address for r in to] == ["alex@test.com", "New@Other.com"] and [r.address for r in cc] == ["cc@else.org"]
    with pytest.raises(EmailError, match="valid"):
        pick(s, ["not-an-address"])
    s = _settings(allow_typed=True, allowed_domains=["test.com", "phcofnj.com"])
    assert [r.address for r in pick(s, ["a@PHCOFNJ.com"])] == ["a@PHCOFNJ.com"]
    with pytest.raises(EmailError, match="Only addresses at"):
        pick(s, ["x@evil.com"])
    s = _settings(allow_typed=True, max_typed=2)
    with pytest.raises(EmailError, match="At most 2"):
        emailer.pick_to_cc(s, ["a@x.com", "b@x.com"], ["c@x.com"])
    assert s.public_status()["allow_typed"] is True


def test_typed_settings_from_ini(tmp_path, monkeypatch):
    shared = tmp_path / "config.ini"; local = tmp_path / "config.local.ini"
    shared.write_text("[email]\nallow_typed_recipients = false\nallowed_domains =\n")
    local.write_text("[email]\nenabled = true\nsmtp_server = m.test\nfrom_email = r@x.com\nto_email = a@x.com\n"
                     "allow_typed_recipients = true\nallowed_domains = phcofnj.com, @Sofannas.com\n")
    monkeypatch.setattr("app.server_settings.ini_paths", lambda: (shared, local))
    s = emailer.load_email_settings()
    assert s.allow_typed and s.allowed_domains == ["phcofnj.com", "sofannas.com"]
