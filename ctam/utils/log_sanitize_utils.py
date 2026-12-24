"""
Final SanitizeLog pass: masks the addresses and passwords configured for a run in the files of
its run folder, then reports any that remain. Used only when SanitizeLog is true.

The exact configured values are masked, so the result does not depend on the password format.
"""

import json
import os
import re
import urllib.parse

MASK = b"******"
# Kind of a secret. A kind is only a label: it selects how the value is matched.
KIND_ADDRESS = "address"    # a .netrc machine (IP address or host name) or an IP address in dut_info.json
KIND_PASSWORD = "password"  # a .netrc password, a password field or a password given as a command option
MIN_SECRET_LEN = 3                  # shorter values would match ordinary text everywhere
MAX_FILE_BYTES = 64 * 1024 * 1024   # larger files (dumps, images) are reported, not read

_IPV4_RE = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9.])")
_PASSWORD_KEY_RE = re.compile(r"(?:password|passwd|pwd)$", re.IGNORECASE)
# A password given as a command option: sshpass -p <pw>, ipmitool ... -P <pw>, --password <pw>
_OPTION_RE = re.compile(
    r"""(?:sshpass\s+-p\s*|ipmitool\b[^|;&]*?\s-P\s*|--password[\s=]+)["']?([^\s"'\\]+)""")


def _strings(data, key=None):
    """Yield (nearest key, string) for every string in nested dict/list data."""
    if isinstance(data, dict):
        for k, v in data.items():
            if k != "description":
                yield from _strings(v, key if k == "value" and key else k)
    elif isinstance(data, list):
        for item in data:
            yield from _strings(item, key)
    elif isinstance(data, str):
        yield key, data


def collect_secrets(dut_config=None, net_rc=None):
    """
    :param dut_config: parsed dut_info.json
    :param net_rc: netrc.netrc object
    :return: sorted list of (kind, value): the .netrc machines and passwords, and the addresses,
             password fields and command option passwords found in dut_config
    """
    found = set()
    for machine, (_, account, password) in (net_rc.hosts.items() if net_rc else ()):
        if machine != "default":
            found.add((KIND_ADDRESS, machine))
        found.update({(KIND_PASSWORD, password), (KIND_PASSWORD, account)})
    for key, text in _strings(dut_config or {}):
        key = str(key or "")
        if _PASSWORD_KEY_RE.search(key):
            found.add((KIND_PASSWORD, text))
        if "version" not in key.lower():  # a.b.c.d version strings are not addresses
            found.update((KIND_ADDRESS, ip) for ip in _IPV4_RE.findall(text)
                         if not ip.startswith(("127.", "0.")))
        found.update((KIND_PASSWORD, value) for value in _OPTION_RE.findall(text))
    return sorted((kind, value) for kind, value in found if value and len(value) >= MIN_SECRET_LEN)


def build_pattern(secrets):
    """
    :return: bytes regex that matches every secret, also in its JSON-escaped and URL-encoded
             form, or None when there is nothing to mask
    """
    parts = []
    for kind, value in secrets:
        for form in {value, json.dumps(value)[1:-1], urllib.parse.quote(value, safe="")}:
            part = re.escape(form.encode())
            if kind == KIND_ADDRESS:
                part = rb"(?<![0-9])" + part + rb"(?![0-9])"  # 10.0.0.1 is not part of 10.0.0.12
            elif value.isdigit() or len(value) < 6:
                # a weak password also occurs as ordinary text: match it only as a whole token
                part = rb"(?<![A-Za-z0-9])" + part + rb"(?![A-Za-z0-9])"
            parts.append(part)
    return re.compile(b"|".join(sorted(parts, key=len, reverse=True))) if parts else None


def sanitize_run_folder(root, secrets):
    """
    Mask the secrets in every file under root, then check the result. Files that hold NUL bytes
    (archives, images) or exceed MAX_FILE_BYTES are not rewritten.

    :return: list of (relative path, reason) for each file that still holds a secret or could
             not be checked. The secret value is never returned.
    """
    pattern = build_pattern(secrets)
    leaks = []
    if pattern is None:
        return leaks
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, root)
            try:
                if os.path.islink(path):
                    continue
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    leaks.append((rel, "file too large to check"))
                    continue
                with open(path, "rb") as f:
                    raw = f.read()
                if b"\x00" not in raw:
                    masked = pattern.sub(MASK, raw)
                    if masked != raw:
                        with open(path, "wb") as f:
                            f.write(masked)
                    raw = masked
                if pattern.search(raw):
                    leaks.append((rel, "possible leak of a configured address or password"))
            except OSError:
                leaks.append((rel, "file could not be checked"))
    return leaks
