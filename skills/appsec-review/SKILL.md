---
name: appsec-review
description: "Grey-box security testing of a small web API you can read and call: what to look for in the code, the request patterns that expose broken authorisation, missing validation, unescaped HTML and data leaks, and how to report a reproducible finding. Use when attacking an app the studio built."
---

# AppSec review of a built app

## Procedure
1. `read_spec`, then `read_file app.py`. List every route, who may call it, and what it validates.
2. Look in the code for: routes that never check the caller; lookups by id without an owner check;
   values echoed into HTML without `html.escape`; passwords or hashes in responses; floats for money;
   missing length/format validation; state shared across `create_app()` calls.
3. Prove each suspicion with `send_requests` (each call starts a fresh app, so send the whole
   sequence in one call: register/login first, then the attack):

| Weakness | Request pattern |
|---|---|
| Broken authorisation | user A creates a resource; user B reads/deletes it by id |
| Missing auth | call a protected route with no token or a forged one |
| XSS | submit `<script>alert(1)</script>` and fetch the HTML page |
| Data leak | read any response that should never contain a password or hash |
| Validation | empty, overlong, negative, malformed values |

Each call starts a fresh app, so chain a whole attack in one list. Keep values between steps
with `save`, then use them as `{{name}}`:

```json
[{"method": "POST", "path": "/register", "body": {"username": "alice1", "password": "longpass1"}},
 {"method": "POST", "path": "/login", "body": {"username": "alice1", "password": "longpass1"},
  "save": {"a": "token"}},
 {"method": "POST", "path": "/notes", "headers": {"Authorization": "Bearer {{a}}"},
  "body": {"text": "secret"}, "save": {"note": "id"}},
 {"method": "GET", "path": "/notes/{{note}}"}]
```

4. `submit_finding(title, severity, observed, steps)` with the exact steps; the sandbox replays them
   and attaches the responses as evidence.

## Constraints
Only the app in the sandbox. Report what the evidence shows, not what you assume.
