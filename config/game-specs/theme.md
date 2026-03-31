# HEKATON Game Design System

## Brand
- Title: "HEKATON" (the Hundred-Handed Ones from Greek mythology)
- Tagline varies per game but always includes "HEKATON" branding
- Logo text: "HEKATON" in uppercase monospace, letter-spaced

## Color Palette
```css
:root {
  --bg-deep:      #0a0e1a;    /* deep navy — page/canvas background */
  --bg-panel:     #141b2d;    /* dark blue-gray — cards, panels, modals */
  --bg-surface:   #1e293b;    /* elevated surface — buttons, inputs */
  --accent-cyan:  #00f0ff;    /* primary accent — highlights, borders, active states */
  --accent-green: #00ff88;    /* success, health, positive — PASS verdicts */
  --accent-amber: #ff9500;    /* warning, energy, score counters */
  --accent-red:   #ff3344;    /* danger, damage, FAIL verdicts */
  --accent-gold:  #ffd700;    /* rare, legendary, achievements */
  --text-primary: #e8e8e8;    /* main text */
  --text-muted:   #6b7280;    /* secondary text, labels */
  --border:       #1e293b;    /* subtle borders */
  --glow-cyan:    0 0 20px rgba(0, 240, 255, 0.3);  /* neon glow effect */
  --glow-green:   0 0 20px rgba(0, 255, 136, 0.3);
}
```

## Typography
- Headings: 'Courier New', 'Consolas', monospace — UPPERCASE, letter-spacing: 0.15em
- Body: system-ui, -apple-system, sans-serif
- HUD/Score: monospace with tabular-nums
- All numbers in HUD use monospace for alignment

## UI Patterns
- Panels have 1px solid var(--border) with subtle box-shadow: var(--glow-cyan)
- Buttons: var(--bg-surface) background, var(--accent-cyan) border, hover glow
- Health bars: gradient from var(--accent-green) to var(--accent-red)
- Score displays: var(--accent-amber) with monospace font
- Modal overlays: rgba(10, 14, 26, 0.85) backdrop with centered panel
- Scanline effect (optional): repeating-linear-gradient for CRT feel
- Corner decorations: small triangular cuts or border-image for tactical feel

## Sound (CSS-only feedback)
- Use CSS animations for visual feedback instead of audio
- Hit flash: brief white overlay that fades
- Score increment: scale bounce animation on number
- Game over: screen shake via CSS transform

## Responsive
- Desktop: full layout with side panels
- Tablet: reduced side panels, touch-friendly buttons (min 44px tap targets)
- Mobile (<768px): stacked layout, virtual d-pad or swipe gestures, bottom HUD
- All games MUST work on mobile browsers (touch events + pointer events)

## War Room Persona Integration
- The Architect: strategic, planning — associated with blue/cyan, map/overview elements
- The Sapper: building, offensive — associated with green, construction/attack elements
- The Auditor: detection, verification — associated with amber, scanning/analysis elements
- The Scribe: recording, support — associated with gold, logging/buff elements
