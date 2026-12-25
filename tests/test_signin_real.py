"""Owner sign-in with real cryptography: tokens signed with a key made here, checked by the
real google.auth.jwt (not the stub the other tests use). No network, no Google account.

Runs wherever google-auth and cryptography are installed; CI installs the pinned
functions/requirements.txt and sets REQUIRE_REAL_JWT=1 so it can't be skipped there.
"""

import base64
import datetime
import hashlib
import hmac
import json
import os
import time
import unittest

from helpers import CLIENT_ID, OWNER_EMAIL, FakeCompute, FakeRequest, load_main, real_google_jwt

JWT, CRYPT = real_google_jwt()
KEY = "friend-token"   # the one page key


def make_key(name):
    """(private key PEM, self-signed certificate PEM). Made fresh each run; nothing is stored."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    who = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(who).issuer_name(who).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()).decode()
    return pem, cert.public_bytes(serialization.Encoding.PEM).decode()


def b64(data):
    return base64.urlsafe_b64encode(data if isinstance(data, bytes) else json.dumps(data).encode()).rstrip(b"=").decode()


@unittest.skipUnless(JWT or os.environ.get("REQUIRE_REAL_JWT"), "google-auth and cryptography are not installed")
class RealSignatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert JWT, "REQUIRE_REAL_JWT is set but google-auth/cryptography could not be imported"
        cls.google_key, cls.google_cert = make_key("stand-in for Google")
        cls.other_key, cls.other_cert = make_key("attacker")

    def setUp(self):
        self.main = load_main(real_jwt=JWT)
        self.assertIs(self.main.google_jwt, JWT)
        self.main._fetch_google_certs = lambda: {"g1": self.google_cert}
        self.main.ping_cached = lambda host, port: None
        self.main._api = FakeCompute(self.main)

    def signin(self, token):
        out, _, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, gtoken=token))
        return json.loads(out)["signin"]["state"]

    def claims(self, **over):
        now = int(time.time())
        c = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "email": OWNER_EMAIL, "email_verified": True,
             "iat": now, "exp": now + 3600, "sub": "1"}
        c.update(over)
        return c

    def token(self, key=None, kid="g1", **over):
        return JWT.encode(CRYPT.RSASigner.from_string(key or self.google_key, kid), self.claims(**over)).decode()

    def test_a_properly_signed_owner_token_is_the_owner_end_to_end(self):
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, gtoken=self.token()))
        st = json.loads(out)
        self.assertEqual((code, st["role"], st["signin"]["state"]), (200, "owner", "ok"))
        self.assertIn("players", st)

    def test_forgeries_are_refused(self):
        good = self.token()
        head, body, sig = good.split(".")
        hs_head, hs_body = b64({"alg": "HS256", "typ": "JWT", "kid": "g1"}), b64(self.claims())
        hs_sig = b64(hmac.new(self.google_cert.encode(), f"{hs_head}.{hs_body}".encode(), hashlib.sha256).digest())
        now = int(time.time())
        cases = {
            "signed by someone else, claiming Google's key id": self.token(key=self.other_key),
            "signed by someone else, own key id": self.token(key=self.other_key, kid="attacker"),
            "payload changed after signing": f"{head}.{b64(self.claims(sub='2'))}.{sig}",
            "signature from another token": f"{head}.{body}.{self.token(sub='3').split('.')[2]}",
            "empty-ish signature": f"{head}.{body}.AAAA",
            "alg none": f"{b64({'alg': 'none', 'kid': 'g1'})}.{body}.AAAA",
            "HS256 keyed with the public certificate": f"{hs_head}.{hs_body}.{hs_sig}",
            "expired": self.token(iat=now - 7200, exp=now - 3600),
            "issued in the future": self.token(iat=now + 600, exp=now + 4200),
            "another app's client ID": self.token(aud="999999999999-zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz.apps.googleusercontent.com"),
            "wrong issuer": self.token(iss="https://accounts.example.com"),
        }
        for name, token in cases.items():
            with self.subTest(name):
                self.assertEqual(self.signin(token), "invalid")
                out, _, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, gtoken=token))
                self.assertEqual(json.loads(out)["role"], "friend")

    def test_real_signature_but_not_an_owner(self):
        self.assertEqual(self.signin(self.token(email="someone@example.com")), "denied")
        self.assertEqual(self.signin(self.token(email_verified=False)), "denied")

    def test_a_token_without_a_key_id_still_needs_a_real_signature(self):
        # The library then tries every certificate: still a genuine check.
        self.assertEqual(self.signin(self.token(kid=None)), "ok")
        self.assertEqual(self.signin(self.token(key=self.other_key, kid=None)), "invalid")

    def test_moderator_with_a_real_signature(self):
        self.main = load_main(real_jwt=JWT, MODERATOR_EMAILS="mod@example.com")
        self.addCleanup(os.environ.pop, "MODERATOR_EMAILS", None)
        self.main._fetch_google_certs = lambda: {"g1": self.google_cert}
        self.main.ping_cached = lambda host, port: None
        self.main._api = FakeCompute(self.main)

        def role(key, token):
            out, _, _ = self.main.page(FakeRequest("GET", "/api/status", key, gtoken=token))
            return json.loads(out)["role"]
        self.assertEqual(role(KEY, self.token(email="mod@example.com")), "moderator")
        self.assertEqual(role(KEY, self.token()), "owner")
        self.assertEqual(role(KEY, self.token(key=self.other_key)), "friend")   # an owner address, not Google's signature
        self.assertEqual(role(KEY, self.token(email="mod@example.com", key=self.other_key)), "friend")
        self.assertEqual(role(KEY, self.token(email="someone@example.com")), "friend")

    def test_a_real_sign_in_becomes_our_24_hour_session(self):
        """Google's RS256 token checked by the real library once, then our HMAC session from there on."""
        from urllib.parse import parse_qsl, urlencode, urlsplit
        self.main = load_main(real_jwt=JWT, SESSION_KEY_SECRET="mc-session-key")
        self.addCleanup(os.environ.pop, "SESSION_KEY_SECRET", None)
        self.main._fetch_google_certs = lambda: {"g1": self.google_cert}
        self.main.ping_cached = lambda host, port: None
        compute = FakeCompute(self.main)
        self.main._api = lambda m, url, timeout=15, **kw: (
            {"payload": {"data": base64.b64encode(b"r" * 64).decode()}} if "secretmanager" in url else compute(m, url, timeout, **kw))
        out, _, headers = self.main.page(FakeRequest("POST", "/api/signin/start", KEY, {}))
        flow = headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        q = dict(parse_qsl(urlsplit(json.loads(out)["url"]).query))
        for token, role in ((self.token(key=self.other_key, nonce=q["nonce"]), None), (self.token(nonce=q["nonce"]), "owner")):
            raw = urlencode({"id_token": token, "state": q["state"]}).encode()
            _, code, headers = self.main.page(FakeRequest("POST", "/signin", raw=raw, cookies={"__session": flow}))
            value = [v for k, v in headers if k == "Set-Cookie"][0].split(";")[0].split("=", 1)[1]
            if role is None:
                self.assertEqual(value, "")   # a forged Google token gets no session
                continue
            self.assertTrue(value.startswith("a."))
            out, _, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, cookies={"__session": value}))
            self.assertEqual(json.loads(out)["role"], role)

    def test_key_rotation_with_real_certificates(self):
        self.main._fetch_google_certs = lambda: {"old": self.other_cert}
        self.assertEqual(self.signin(self.token()), "invalid")
        self.main._fetch_google_certs = lambda: {"g1": self.google_cert}
        self.main._certs["tried"] -= self.main.CERTS_MIN_REFETCH + 1
        self.assertEqual(self.signin(self.token()), "ok")


if __name__ == "__main__":
    unittest.main()
