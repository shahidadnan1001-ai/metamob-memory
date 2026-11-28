# Lava Lagoon Tycoon — Open Tasks

## Shop and purchases
- GA-412: Move the remaining hard-coded product ids in the old LavaShopGui script into ProductCatalog. Owner: contract Lua dev. Due before the Weekend Shop Blitz code freeze.
- GA-418: Add blitz_dec event tags and limited-time flags for the six Weekend Shop Blitz items.
- GA-421: Add unit tests for the ProcessReceipt idempotency path (duplicate PurchaseId must not double grant).

## Live events
- GA-430: Build the snowflake quest line UI for the Winter Lava Festival.
- GA-433: Festival countdown banner in the lobby, driven by the live-event calendar config.

## Tech debt
- GA-440: Convert PlayerDataService to --!strict and remove the last SetAsync call.
- GA-447: Replace polling in the plot upgrade loop with event-driven updates to cut server CPU.

## Bugs
- GA-452: Players occasionally see the old price in the shop UI after a sale ends; Prices config is cached on the client for too long.
