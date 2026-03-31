# HEKATON: War Room Tower Defense

Build a tower defense browser game. Multi-file project: index.html, css/style.css, css/animations.css, js/game.js, js/towers.js, js/enemies.js, js/waves.js, js/ui.js, js/map.js, tests/test_game.js, package.json.

## Theme
Colors: background #0a0e1a, panels #141b2d, surfaces #1e293b, cyan accent #00f0ff, green #00ff88, amber #ff9500, red #ff3344, gold #ffd700, text #e8e8e8. Monospace HUD. Title: "HEKATON — WAR ROOM DEFENSE". Tactical/terminal aesthetic with neon glow effects.

## Map
20x15 grid canvas. Predefined winding path from left ENTRY to right EXIT. Path tiles glow cyan. Placeable zones shown as dashed squares. Circuit-board background pattern.

## 4 Tower Types (War Room Personas)
1. **Architect** (cyan, 100cr) — Long range, slow, high single damage beam. Upgrades: Extended Range → Piercing (2 targets) → Reveal cloaked.
2. **Sapper** (green, 75cr) — Medium range, fast, splash damage explosive. Upgrades: Rapid Fire → Cluster Bombs → Overcharge burst.
3. **Auditor** (amber, 125cr) — Slows enemies 30% for 3s. Upgrades: Deep Scan (50%) → Vulnerability (+25% damage from all) → Kill Switch (instant kill <10% HP).
4. **Scribe** (gold, 50cr) — No damage, buffs adjacent towers +20% fire rate. Upgrades: Extended range → +30% buff → SITREP Burst (mass fire).

## 5 Enemy Types
- **Bug** (gray-green): slow, low HP. **Exploit** (red): fast, packs of 5. **Rootkit** (purple): cloaked until detected. **Worm** (green): splits into 2 on death. **Zero-Day** (red/black boss): every 5 waves, huge HP, immune to slow.

## Economy
Start 500cr. Kill rewards: Bug=10, Exploit=8, Rootkit=20, Worm=15, Zero-Day=100. Sell at 60%. 5% interest per wave (max 50).

## 20 Waves
1-5: Bugs. 6-10: +Exploits, Rootkits at 8. 11-15: +Worms. 16-20: all types, bosses at 5/10/15/20. 15s countdown, "SEND NEXT WAVE" skip button. Speed: 1x/2x/3x.

## HUD
Top: wave counter, score (amber), lives (20, hearts), credits. Right panel (desktop)/bottom drawer (mobile): tower selection 2x2 grid, selected tower info, upgrade/sell. Floating damage numbers. Wave announcement.

## Controls
Mouse click: select/place towers. Keys 1-4: quick-select tower. Space: next wave. Escape: deselect. Touch support. Tower placement shows range circle ghost.

## Visual Polish
Range circles semi-transparent. Projectile trails. Enemy HP bars above sprites. Death particle burst. Build animation. Path animated dashes.

## Testing
Export game config and pure logic (damage calc, wave composition, tower stats) via module.exports. Use jsdom to validate index.html has canvas, score display, tower buttons. Package.json with jest + jsdom devDependencies. TEST: npm test.
