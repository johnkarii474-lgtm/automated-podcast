#!/usr/bin/env python3
"""Encrypt and persist Acast browser storage between ephemeral GitHub runners."""
import argparse, json, os, secrets
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken

ROOT = Path(__file__).resolve().parent
ENCRYPTED = ROOT / "secrets" / "acast_storage_state.enc"
PLAIN = ROOT / "output" / "acast" / "storage_state.json"
ROTATED = ROOT / "output" / "acast" / "rotated_storage_state.json"

def cipher():
    key = os.getenv("ACAST_SESSION_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("Missing ACAST_SESSION_ENCRYPTION_KEY Actions secret.")
    try:
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("ACAST_SESSION_ENCRYPTION_KEY is not a valid Fernet key.") from exc

def restore():
    PLAIN.parent.mkdir(parents=True, exist_ok=True)
    if ENCRYPTED.exists():
        try:
            state = json.loads(cipher().decrypt(ENCRYPTED.read_bytes()).decode("utf-8"))
        except InvalidToken as exc:
            raise RuntimeError("Cannot decrypt saved Acast session; check the encryption key.") from exc
        source = "encrypted repository session"
    else:
        raw = os.getenv("ACAST_STORAGE_STATE", "").strip()
        if not raw:
            raise RuntimeError("No encrypted session exists yet. A one-time normal Acast sign-in is required.")
        state = json.loads(raw)
        source = "initial ACAST_STORAGE_STATE secret"
    if not isinstance(state, dict) or not isinstance(state.get("cookies", []), list):
        raise RuntimeError("Acast storage state has an unexpected format.")
    PLAIN.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    env_file = os.getenv("GITHUB_ENV")
    if env_file:
        delimiter = "ACAST_STATE_" + secrets.token_hex(16)
        with open(env_file, "a", encoding="utf-8") as stream:
            stream.write(f"ACAST_STORAGE_STATE<<{delimiter}\n")
            stream.write(json.dumps(state, ensure_ascii=False))
            stream.write(f"\n{delimiter}\n")
    print(f"ACAST_SESSION_RESTORED: {source}; no plaintext session is committed.")

def seal():
    if not ROTATED.is_file():
        print("ACAST_SESSION_NOT_ROTATED: no authenticated state captured; keeping prior session.")
        return
    state = json.loads(ROTATED.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or not isinstance(state.get("cookies", []), list):
        raise RuntimeError("Refusing to encrypt invalid Acast storage state.")
    ENCRYPTED.parent.mkdir(parents=True, exist_ok=True)
    token = cipher().encrypt(json.dumps(state, ensure_ascii=False).encode("utf-8"))
    temp = ENCRYPTED.with_suffix(".enc.tmp")
    temp.write_bytes(token)
    temp.replace(ENCRYPTED)
    print("ACAST_SESSION_ENCRYPTED: refreshed authenticated state ready for commit.")

if __name__ == "__main__":
    import sys
    if len(sys.argv) != 2 or sys.argv[1] not in {"restore", "seal"}:
        raise SystemExit("Usage: python acast_session_store.py restore|seal")
    restore() if sys.argv[1] == "restore" else seal()
