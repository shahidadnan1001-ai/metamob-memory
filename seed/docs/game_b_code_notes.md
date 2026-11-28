# Sky Pet Rescue — Code Notes

## Architecture overview
Sky Pet Rescue (Game B) uses the same service layout as the rest of the MetaMob portfolio: server services in ServerScriptService/Services, shared modules in ReplicatedStorage/Modules, and all purchases handled server-side in ProcessReceipt with PurchaseId idempotency. The game is written in strict Luau.

## Pet system
PetService owns hatching, rescue missions and pet levelling. Pet definitions live in the PetCatalog module (rarity, base stats, rescue zone). Hatch odds are shown in-game for every egg and are configured in ReplicatedStorage/Config/HatchOdds; changing odds requires a product sign-off because odds are player-facing.

## Starter pack implementation
The starter pack is a single developer product offered once in the first session by OnboardingService and again from the shop for 72 hours. The displayed price comes from ReplicatedStorage/Config/Prices/StarterPack. Release v2.4 (2026-10-06) moved the starter pack offer from the end of the tutorial to after the first rescue mission; this is the change that preceded the Day-1 conversion drop investigated in November.

## Known issues
- Pet follow pathing is expensive on servers above 30 players; capped at 6 visible pets per player.
- The rescue mission timer can desync after a server migration; tracked as GB-288.
