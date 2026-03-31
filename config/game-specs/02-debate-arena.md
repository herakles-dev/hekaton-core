# HEKATON: Debate Arena

Build a deck-building card battle browser game. Multi-file: index.html, css/style.css, css/cards.css, css/battle.css, js/game.js, js/cards.js, js/deck.js, js/battle.js, js/ai.js, js/ui.js, tests/test_game.js, package.json.

## Theme
Colors: bg #0a0e1a, panels #141b2d, cyan #00f0ff, green #00ff88, amber #ff9500, red #ff3344, gold #ffd700, text #e8e8e8. Title: "HEKATON — DEBATE ARENA". Monospace headings. Card borders glow by rarity.

## Concept
You are The Sapper (green) building code artifacts. AI opponent is The Auditor (amber) attacking with bugs. Build Code Quality to 100 before Build Health hits 0. Turn-based.

## Sapper Cards (Player)
*Artifacts:* Clean Function (+8 CQ, 1E), Unit Test (+5 CQ/+10 after Artifact, 1E), API Endpoint (+12, 2E), Database Schema (+10/shield 5, 2E), Microservice (+18/draw 1, 3E), Full Stack Module (+25/heal 10, 4E).
*Defense:* Error Handler (block 1, 1E), Input Validation (block 2, 2E), Rate Limiter (skip attack, 2E), Circuit Breaker (block all/reflect 50%, 3E).
*Tools:* Refactor (draw 2, 1E), Code Review (peek 2/discard 1, 1E), CI Pipeline (double next artifact, 2E), Rollback (undo last attack, 3E).

## Auditor Cards (AI)
*Attacks:* Bug Report (8 dmg), Failed Test (6 dmg/-3 CQ), Security Audit (12 dmg), Race Condition (10 dmg/discard 1), Memory Leak (5/turn 3 turns), Zero-Day Exploit (20 dmg, ignores block).
*Debuffs:* Code Smell (next artifact -3), Technical Debt (+1 energy cost), Scope Creep (hand size -2 for 2 turns).

## Mechanics
100 Build Health, 0/100 Code Quality. Energy: 3/turn, +1 every 3 turns (max 6). Draw 4/turn, max hand 7. Player plays → Auditor plays 1-2 → resolve effects. Win at 100 CQ. Lose at 0 HP.

## AI Behavior
CQ<30: 1 card, commons. CQ 30-60: 1-2 cards, uses debuffs. CQ>60: 2 cards, DOT and legendary.

## Card Visuals
120x170px rounded rects. Rarity borders: Common=gray, Uncommon=cyan, Rare=amber, Legendary=gold+glow. Top: CSS geometric icon. Center: name+type. Top-right: cost circle. Bottom: description+stats. Hover: scale 1.2x. Play animation: fly to center.

## Deck Builder
All cards unlocked. Deck: 12-20 cards, min 4 artifacts, min 2 defense. Grid display, filter by type/rarity, click to add/remove. Stats: avg cost, type distribution. Save to localStorage.

## UI Layout
Title screen: HEKATON logo, BATTLE + DECK BUILDER buttons. Battle: hand (bottom fanned), play zone (center), Auditor zone (top), HP bars (sides), energy orbs, CQ progress bar. End: "BUILD PASSED" (green) or "BUILD FAILED" (red) with stats.

## Mobile
Cards stack vertically, tap to select, tap play zone to play, swipe to scroll hand.

## Testing
Export card database, damage formulas, deck validation, AI card selection via module.exports. Test in Jest: card stats integrity, battle math, deck min/max. Use jsdom to verify index.html structure. Package.json with jest+jsdom. TEST: npm test.
