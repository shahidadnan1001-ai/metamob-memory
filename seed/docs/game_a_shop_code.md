# Lava Lagoon Tycoon — Shop Code Architecture

## Overview
All shop purchases in Lava Lagoon Tycoon (Game A) go through a single server-side service. The client only ever asks the server to start a purchase; it never grants items, currency or boosts itself. If you are about to change the shop, read this note and the Game A Lua coding rules first, and check the live-event calendar for upcoming code freezes.

## ShopService.lua
ShopService lives in ServerScriptService/Services/ShopService.lua and owns the whole purchase flow. It exposes one RemoteFunction, Shop.RequestPurchase, which validates the product id against the ProductCatalog, checks the player's eligibility (owned passes, event-only items, level gates) and then calls MarketplaceService:PromptProductPurchase. ShopService also fires Shop.Updated to refresh client UI after a successful grant.

## ProductCatalog module
ProductCatalog (ReplicatedStorage/Modules/ProductCatalog.lua) is the single source of truth for every developer product and game pass: product id, display name, item grants and the event tag (for example, items that only appear during Weekend Shop Blitz). Never hard-code product ids anywhere else.

## Server-authoritative purchases (ProcessReceipt)
Items are granted only inside the MarketplaceService.ProcessReceipt callback on the server. The handler looks up the product in ProductCatalog, grants the items through the PlayerData service, and returns Enum.ProductPurchaseDecision.PurchaseGranted only after the grant has been saved. If saving fails, it returns NotProcessedYet so Roblox retries the receipt.

## Idempotency keys
Every receipt is keyed by its PurchaseId. Before granting, ProcessReceipt writes the PurchaseId into the player's ProcessedReceipts set via UpdateAsync; if the key is already present the grant is skipped and PurchaseGranted is returned. This makes retries and server shutdowns safe and prevents double grants.

## Price config
Display prices and sale flags live in ReplicatedStorage/Config/Prices (one ModuleScript per shop category). Changing a price there changes only what the UI shows; the actual Robux price is set on the developer product in the Creator Dashboard, so price edits must be done in both places in the same release.
