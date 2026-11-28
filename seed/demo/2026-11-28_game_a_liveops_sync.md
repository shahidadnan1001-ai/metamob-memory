# Game A Live-Ops Sync (2026-11-28)

Attendees: Tom Lindqvist (Head of Engineering), Priya Sharma (Product Manager), the Game A live-ops owner and Diego Ramos (contract Lua dev).

Weekend Shop Blitz schedule change: the Lava Lagoon Tycoon Weekend Shop Blitz moves from Friday 2026-12-04 to Saturday 2026-12-05, starting at 18:00 UTC and running for 48 hours. The code freeze for the Weekend Shop Blitz moves to Thursday 2026-12-03 at 18:00 UTC. Reason: the Friday slot clashes with a large platform-wide event, and Saturday evenings historically bring higher concurrent players.

New Game A Lua coding rule: rate-limit shop RemoteEvents. ShopService must allow at most 5 purchase requests per player per 10 seconds, enforced server-side with a token bucket per player. Requests over the limit are dropped silently and logged. This applies to Shop.RequestPurchase and every other shop remote, effective immediately for all new pull requests.

Founder update (confidential): Maya confirmed by message that the Turbo Kart Legends acquisition LOI will be sent on 2026-12-10, earlier than planned, with the opening offer unchanged at $3.4M.
