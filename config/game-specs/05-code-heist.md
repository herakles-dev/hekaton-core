# HEKATON: Code Heist

Build a stealth puzzle browser game. Multi-file: index.html, css/style.css, css/level.css, css/hud.css, js/game.js, js/player.js, js/level.js, js/guards.js, js/cameras.js, js/lasers.js, js/hacking.js, js/stealth.js, js/levels.js, js/ui.js, tests/test_game.js, package.json.

## Theme
Colors: bg #0a0e1a, panels #141b2d, cyan #00f0ff, green #00ff88, amber #ff9500, red #ff3344, gold #ffd700, text #e8e8e8. Title: "HEKATON — CODE HEIST". Subtitle: "Infiltrate. Hack. Extract." Monospace HUD. Green-on-black terminal hack screens.

## Core Loop
Briefing → Navigate level avoiding guards/cameras → Hack terminals (minigame) → Steal data → Reach exit → Score screen.

## Player
Top-down, 8-direction movement. Walk (quiet/slow), Run (Shift: loud/fast), Crouch (Ctrl: slower/reduced detection). Abilities: EMP Burst (2 charges: disable cameras/lasers 8s), Dash (10s cd: brief invisibility+speed), Decoy (1 charge: distract guards). 1 hit = detected = fail. Cyan figure.

## Stealth System
Detection meter 0-100%: 0-30% caution (amber pulse), 31-70% suspicious (guard investigates), 71-99% alert (guard pursues), 100% FAIL. Running = 6-tile noise radius, walking = 2, crouch = 0. Shadow zones = -50% detection speed. Meter drains 5%/sec when hidden.

## Guards
Patrol waypoints, pause 2s each. Vision cone: 90deg, 8 tiles, rendered semi-transparent. States: Patrol (green cone) → Suspicious (amber, investigates noise 5s) → Alert (red, pursues 10s, wider cone) → Disabled (EMP'd 8s). Cannot be killed.

## Cameras
Fixed position, rotate 180deg (3s sweep). 60deg cone, 10 tiles. 2x detection rate. Disable: hack terminal (3s) or EMP. Reactivate 30s unless terminal-hacked. Visual: sweeping cyan/red cone.

## Laser Grids
Horizontal/vertical beams. Some constant, some pulse (2s on/off). Touch = +40% detection + red flash. Disable via control terminal.

## Hacking Minigame
4x4 grid of symbols, match shown pattern by clicking to rotate. Time: 8s (easy) to 4s (hard). Fail = +30% detection + alert. Symbols: geometric shapes in Hekaton colors. Green-on-black retro screen.

## 7 Levels
1: "Perimeter" — 2 guards, tutorial. 2: "Lobby" — 3 guards, 2 cameras, steal keycard. 3: "Security Wing" — 4 guards, 4 cameras, 1 laser. 4: "Data Center" — 5 guards, 3 cameras, 2 lasers, hack 3 terminals. 5: "Executive Floor" — 4 elite guards (wider cones), 6 cameras, 2 lasers. 6: "Bunker" — 6 guards, 4 cameras, 3 lasers, narrow corridors. 7: "Root Access" — 8 guards, 8 cameras, 4 lasers, 360-vision boss guard, steal root key + escape.

## Scoring
Time: gold<60s, silver<120s, bronze<180s. Stealth: Ghost(<10% peak), Shadow(<30%), Agent(<70%). Optional objectives per level. 1-3 stars. Best scores in localStorage.

## UI
Game: top-down level. Top: level name, timer (amber mono), detection meter (green→red bar). Bottom: abilities with charges. Briefing: mission dossier overlay. Debrief: time, rating, stars, objectives. Minimap top-right (walls+player only). Pause: Escape.

## Controls
WASD: move. Shift: run. Ctrl: crouch. E: interact/hack. Q: decoy. F: EMP. Space: dash. Esc: pause. Mobile: virtual joystick left, ability buttons right.

## Visuals
Dark tiles with grid. Walls with depth border. Guard cones = colored triangles. Lasers = red glow lines. Dash trail = fading cyan dots. Terminals = pulsing green squares. Screen edge glows with detection level.

## Testing
Export stealth math (detection rates, noise radii), level definitions, hack puzzle logic, guard patrol system via module.exports. Jest: detection calc, level has entry+exit, hack puzzle solvable. jsdom for HTML. Package.json with jest+jsdom. TEST: npm test.
