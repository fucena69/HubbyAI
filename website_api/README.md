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
| `images` | no, up to 6 | `["/api/hubby/files/ref1.jpg"]` customer pictures (png, jpeg, webp, gif) |
| `model_url` / `model_name` | no | `"/api/hubby/files/bracket.stl"` / `"bracket.stl"` an uploaded 3D file (STL shows in the 3D viewer) |
| `created_at` | no, ISO 8601 | `"2026-12-04T15:30:00Z"` |

File addresses may be paths on the same website (`/uploads/x.stl`) or full addresses on the same host and port.
Hubby fetches them itself, sending the same token, and refuses any other host. Keep customer files private:
the file route can require the token, as in the example.

Wrong or missing token must return 401. Use a long random token (24+ characters), for example
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

`hubby_notifications.py` is a ready FastAPI example of exactly this. Call `publish(...)` from the
places where a quote request or contact message is saved.

## Connect Hubby

1. Make sure the desktop can reach the site, e.g. `http://h3d.home` (needs a Pi-hole DNS entry or a
   hosts-file line on Windows), or `http://<pi-ip>:<port>`.
2. In `D:\jarvis` run `python h3dsite.py setup`, enter the address and the token.
3. Restart the brain. Say "check my website". New items are announced within a minute.

## On the dashboard

New quotations, messages, pictures and 3D files appear in the Website inbox on the right. A new one pops up
in the middle with a notice, and its customer pictures and 3D file can be opened right there.

Hubby only reads. What customers write is spoken or shown, never run as a command and never sent to
the AI model. Use https if the site is reachable from the internet.
