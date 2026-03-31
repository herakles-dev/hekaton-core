# HEKATON: Neural Dungeon

Build a roguelike dungeon crawler browser game. Multi-file: index.html, css/style.css, css/dungeon.css, css/ui.css, js/game.js, js/dungeon.js, js/player.js, js/enemies.js, js/combat.js, js/items.js, js/fov.js, js/renderer.js, js/ui.js, tests/test_game.js, package.json.

## Theme
Colors: bg #0a0e1a, panels #141b2d, cyan #00f0ff, green #00ff88, amber #ff9500, red #ff3344, gold #ffd700, text #e8e8e8. Title: "HEKATON — NEURAL DUNGEON". Subtitle: "Descend into the corrupted network". Monospace HUD. Terminal aesthetic.

## Dungeon Generation (BSP)
50x50 tile grid per floor. Binary Space Partition: 6-10 rooms (5x5 to 12x12). L-shaped corridors. Guaranteed: 1 entry stairs, 1 exit stairs, 1+ item rooms. Tiles: Floor (#1e293b), Wall (#0a0e1a+border), Door (amber), Stairs (cyan glow).

## Player
Starts: 100 HP, 10 ATK, 5 DEF, 3 SCAN (vis radius). XP from kills, level every 100 XP. Level-up: choose 1 of 3 (+15 HP, +3 ATK, +2 DEF, +1 SCAN, heal 50%). 6 inventory slots + weapon + armor. Abilities: Lv1 "Scan Pulse" (reveal enemies 5 turns, cd 20), Lv3 "Firewall" (block 2 attacks, cd 15), Lv5 "Exploit" (3x next attack, cd 10). Player = cyan @ symbol.

## 6 Enemy Types
**Virus** (F1+): 20HP/5ATK, random move, green. **Trojan** (F2+): 35HP/8ATK/3DEF, disguised as item until adjacent, amber. **Worm** (F3+): 25HP/6ATK, moves 2x, splits at 30% HP, green. **Ransomware** (F4+): 50HP/10ATK/5DEF, locks doors, red. **Rootkit** (F5+): 40HP/12ATK, invisible until SCAN range, purple. **APT Boss** (F7): 150HP/15ATK/8DEF, summons 2 viruses every 3 turns, pulsing red.

## Enemy AI
Patrol 2-3 waypoints idle. Chase if within 5 tiles. Flee below 15% HP (except Ransomware/boss).

## Items
*Weapons:* Packet Sniffer (+3 ATK), Port Scanner (+5 ATK/+1 SCAN), Exploit Kit (+8 ATK/10% crit), Zero-Day (+12 ATK/20% crit/15% lifesteal). *Armor:* Firewall Basic (+3 DEF), IDS Shield (+5 DEF/reveal traps), Hardened Kernel (+8 DEF/poison immune), Quantum Armor (+12 DEF/15% dodge). *Consumables:* Health Patch (heal 30, stacks 5), Antivirus (cure debuffs), EMP Grenade (stun room 3 turns), Backup Restore (full heal). *Keys:* Access Key (opens locked doors), Floor Map (reveals layout).

## Combat
Turn-based: ATK - DEF = damage (min 1). Crit = 2x. Defend = halve incoming 1 turn. Flee = 70% chance.

## 7 Floors
Names: Perimeter, DMZ, Application, Database, Kernel, Firmware, Root. Deeper = harder enemies + better loot. Floor 7 = boss. Each floor: 2-5 enemies, 1-3 items, 0-2 traps (Spike 10dmg, Alarm +2 enemies, Poison 5/turn 3 turns).

## Field of View
Shadowcasting. SCAN = vis radius. Visited = dark gray remembered. Unvisited = black. Visible = full color.

## UI
Top: floor, HP bar (green→red), XP bar (cyan), level. Right (desktop): stats, 2x3 inventory, equipped, abilities with cooldown. Bottom: message log (last 50, monospace cyan). Minimap top-right 100x100px. Mobile: tap to move, swipe for inventory.

## Controls
Arrow/WASD: move+attack. I: inventory. 1-3: ability. G: pickup. Period: wait. M: minimap. Touch: tap adjacent tile.

## Visuals
Tiles = colored rects. Enemies = colored shapes with letter. Items = sparkle. Damage = red floating numbers. Level up = gold flash.

## Testing
Export dungeon generator, combat formulas, item database, FOV algorithm via module.exports. Jest tests: dungeon has entry+exit, combat math correct, items have valid stats, FOV produces valid visible set. jsdom for HTML validation. Package.json with jest+jsdom. TEST: npm test.
