# Game A Live-Ops Sync (2026-11-28)

Attendees: Tom Harris (Head of Engineering), Mark Lee (Product Manager), the Game A live-ops owner and Sam Brown (contract Lua dev).

Weekend Shop Blitz schedule change: the Lava Lagoon Tycoon Weekend Shop Blitz moves from Sunday 2026-12-06 to Saturday 2026-12-12, starting at 18:00 UTC and running for 48 hours. The code freeze for the Weekend Shop Blitz moves to Thursday 2026-12-10 at 18:00 UTC. Reason: Sunday 6 December clashes with a large platform-wide event, and Saturday evenings historically bring higher concurrent players.

New Game A Lua coding rule: rate-limit shop RemoteEvents. ShopService must allow at most 5 purchase requests per player per 10 seconds, enforced server-side with a token bucket per player. Requests over the limit are dropped silently and logged. This applies to Shop.RequestPurchase and every other shop remote, effective immediately for all new pull requests.

Founder update (confidential): David confirmed by message that the Turbo Kart Legends acquisition LOI will be sent on 2026-12-10, earlier than planned, with the opening offer unchanged at $3.4M.
