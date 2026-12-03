"""Make the PITWALL_PASSWORD_HASH value for the dashboard login.

    python pitwall/live/hashpw.py

Type the password when asked (it is not shown). Put the printed hash in the host's secrets as
PITWALL_PASSWORD_HASH. The password itself is never stored anywhere.
"""
import getpass

import bcrypt

pw = getpass.getpass("New dashboard password: ")
if len(pw) < 10:
    raise SystemExit("Use at least 10 characters.")
if pw != getpass.getpass("Repeat it: "):
    raise SystemExit("Passwords differ.")
print(bcrypt.hashpw(pw.encode(), bcrypt.gensalt(12)).decode())
