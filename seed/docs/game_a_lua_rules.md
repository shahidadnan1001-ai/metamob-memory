# Lava Lagoon Tycoon — Lua Coding Rules

## Luau strict mode
Every new or edited script in Game A starts with --!strict. Fix all type errors before opening a pull request; do not silence them with any-casts unless a reviewer agrees. Shared types live in ReplicatedStorage/Types.

## No client-trusted purchases
The client is never trusted for anything that grants value. Purchases, currency changes, item grants and event rewards are decided on the server only. RemoteEvents and RemoteFunctions must validate every argument (type, range, ownership) on the server and silently drop invalid calls. Never pass prices or quantities from the client.

## DataStore retries with UpdateAsync
Player data writes use UpdateAsync, never SetAsync, so concurrent servers cannot overwrite each other. Wrap DataStore calls in the shared Retry helper: up to 5 attempts with exponential backoff starting at 1 second. Respect DataStore request budgets and never write player data more than once every 6 seconds per key outside of purchases and player removal.

## Naming conventions
- Services: PascalCase with a Service suffix (ShopService, PlayerDataService).
- Modules: PascalCase (ProductCatalog). Local variables and functions: camelCase. Constants: UPPER_SNAKE_CASE.
- RemoteEvents are named Domain.Action, for example Shop.RequestPurchase or Event.ClaimReward.

## Pull request review rules
All changes go through a pull request into the game-a/main branch. Shop, purchase and DataStore code needs approval from a core-team engineer, not only another contractor. Each PR states what was tested in a private test server. No merges during the 48-hour code freeze before a live event unless it is a hotfix approved by the Game A lead.
