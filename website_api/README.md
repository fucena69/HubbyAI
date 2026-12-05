# Hobbyist3D website -> Hubby notifications

Hubby (on your desktop) asks the website for new quotations and messages every minute.
The website never connects to Hubby, so nothing on your desktop is exposed, and nothing is lost
while the desktop is off: Hubby catches up from the last id it announced.

## The one thing the website must provide

`GET /api/hubby/notifications` with header `Authorization: Bearer <HUBBY_TOKEN>`

| query | meaning |
|---|---|
| `after=N&limit=50` | items with id greater than N, oldest first (used for alerts) |
| `latest=N` (max 20) | the N newest items, newest first (used for "check my website") |
| `type=quotation` or `type=message` | optional filter |

Response: `{"items": [ {...}, {...} ]}`. Each item:

| field | required | example |
|---|---|---|
| `id` | yes, integer, always increasing | `42` |
| `type` | yes | `"quotation"` or `"message"` |
| `name` | no | `"Juan Dela Cruz"` |
| `title` | no | `"PLA bracket x3"` |
| `summary` | no | `"3 parts, 120 g each, rush"` |
| `contact` | no | `"juan@example.com"` |
| `amount` / `currency` | no | `450` / `"PHP"` |
| `created_at` | no, ISO 8601 | `"2026-12-04T15:30:00Z"` |

Wrong or missing token must return 401. Use a long random token (24+ characters), for example
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

`hubby_notifications.py` is a ready FastAPI example of exactly this. Call `publish(...)` from the
places where a quote request or contact message is saved.

## Connect Hubby

1. Make sure the desktop can reach the site, e.g. `http://h3d.home` (needs a Pi-hole DNS entry or a
   hosts-file line on Windows), or `http://<pi-ip>:<port>`.
2. In `D:\jarvis` run `python h3dsite.py setup`, enter the address and the token.
3. Restart the brain. Say "check my website". New items are announced within a minute.

Hubby only reads. What customers write is spoken or shown, never run as a command and never sent to
the AI model. Use https if the site is reachable from the internet.
