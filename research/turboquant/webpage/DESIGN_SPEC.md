# TurboQuant Webpage — Design Specification

**Version:** 1.0
**Date:** 2026-03-28
**For:** Frontend Builder Agent
**Status:** Ready for implementation

---

## Overview

A single-page research publication for TurboQuant — an ICLR 2026 paper from Google on near-optimal
KV cache quantization. The aesthetic is research journal meets interactive textbook. Think
Distill.pub typography and whitespace, 3Blue1Brown visualization philosophy, Bartosz Ciechanowski
interactivity depth.

Three audiences are served simultaneously through progressive disclosure: curious newcomers see
visual metaphors; practitioners get algorithm steps and config; experts get theorems, proofs, and
Wolfram Alpha verification links.

---

## 1. Color Tokens

### Primary Palette

| Token | Hex | Usage |
|-------|-----|-------|
| `--bg-base` | `#0d1117` | Page background |
| `--bg-surface` | `#161b22` | Cards, panels, elevated surfaces |
| `--bg-surface-2` | `#1c2128` | Nested surfaces, code backgrounds |
| `--bg-hover` | `#21262d` | Interactive element hover states |
| `--text-primary` | `#e6edf3` | Main body copy |
| `--text-secondary` | `#8b949e` | Captions, metadata, secondary labels |
| `--text-tertiary` | `#484f58` | Placeholder text, grid lines, dividers |
| `--border` | `#30363d` | Borders, separators |
| `--border-subtle` | `#21262d` | Subtle borders on dark surfaces |

### Accent (Warm Amber — Primary Choice)

Rationale: Amber reads as "mathematical illumination" rather than corporate tech. It evokes
chalkboard-chalk contrast, suggests the warmth of insight, and provides excellent WCAG AA contrast
against the dark background. It avoids the cold blue/cyan overused in AI branding.

| Token | Hex | Usage |
|-------|-----|-------|
| `--accent` | `#f0a030` | Primary CTA, active nav dots, key highlights |
| `--accent-dim` | `#b87820` | Hover state on accent elements |
| `--accent-glow` | `rgba(240, 160, 48, 0.15)` | Glow behind accent elements, theorem cards |
| `--accent-subtle` | `rgba(240, 160, 48, 0.08)` | Background tint on focused/selected items |

### Math Highlight (Electric Teal — Secondary)

Rationale: Distinct from amber to visually separate interactive math elements from navigation/UI
accent. Teal suggests precision and computation. Used exclusively for formulas, KaTeX blocks, and
mathematical variables.

| Token | Hex | Usage |
|-------|-----|-------|
| `--math` | `#2dd4bf` | KaTeX formula highlights, variable names |
| `--math-dim` | `#1a9f8e` | Hover states on math elements |
| `--math-glow` | `rgba(45, 212, 191, 0.12)` | MathBlock background glow |

### Semantic Colors

| Token | Hex | Usage |
|-------|-----|-------|
| `--success` | `#3fb950` | PASS benchmarks, "near-perfect" cosine sim gauges |
| `--success-dim` | `rgba(63, 185, 80, 0.15)` | Background on success result cells |
| `--warning` | `#d29922` | Marginal results, attention callouts |
| `--error` | `#f85149` | FAIL states, memory overflow warning (the red bar) |
| `--info` | `#388bfd` | Informational callouts, paper links |

### Graph Paper Grid

Applied as `background-image` on section backgrounds — not a solid color:

```css
background-image:
  linear-gradient(rgba(48, 54, 61, 0.4) 1px, transparent 1px),
  linear-gradient(90deg, rgba(48, 54, 61, 0.4) 1px, transparent 1px);
background-size: 32px 32px;
```

Sections that use graph paper: Hero, The Insight, The Grid, The Proof.
Sections without (clean): The Problem, The Fix, The Application, The Results, The Code.

---

## 2. Typography

### Font Stack

```css
/* Import order (Google Fonts) */
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@300;400;500;600;700&family=Source+Serif+4:ital,wght@0,300;0,400;0,600;1,400&family=JetBrains+Mono:wght@400;500&display=swap');

--font-heading: 'Space Grotesk', -apple-system, sans-serif;
--font-body: 'Source Serif 4', Georgia, serif;
--font-mono: 'JetBrains Mono', 'Fira Code', monospace;
```

**Rationale:**
- Space Grotesk: Geometric sans with personality — the rounded terminals read as approachable but
  rigorous. Better character differentiation than Inter at large sizes.
- Source Serif 4: Variable weight serif with optical sizing. The academic default. Comfortable for
  multi-paragraph reading. Italics render cleanly for math variable names in prose.
- JetBrains Mono: Ligatures disabled by default (they confuse operators for newcomers). 400/500
  weights used — heavier than 300 to ensure legibility on dark background.

### Type Scale

| Role | Property | Value |
|------|----------|-------|
| `--text-xs` | font-size | 0.75rem / 12px |
| `--text-sm` | font-size | 0.875rem / 14px |
| `--text-base` | font-size | 1rem / 16px |
| `--text-lg` | font-size | 1.125rem / 18px |
| `--text-xl` | font-size | 1.25rem / 20px |
| `--text-2xl` | font-size | 1.5rem / 24px |
| `--text-3xl` | font-size | 1.875rem / 30px |
| `--text-4xl` | font-size | 2.25rem / 36px |
| `--text-5xl` | font-size | 3rem / 48px |
| `--text-6xl` | font-size | 3.75rem / 60px |
| `--text-hero` | font-size | clamp(2.5rem, 6vw, 5rem) |

### Type Styles

```css
/* Section heading — large, geometric */
.heading-section {
  font-family: var(--font-heading);
  font-size: var(--text-4xl);
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.1;
  color: var(--text-primary);
}

/* Sub-heading — medium, geometric */
.heading-sub {
  font-family: var(--font-heading);
  font-size: var(--text-2xl);
  font-weight: 600;
  letter-spacing: -0.01em;
  line-height: 1.3;
  color: var(--text-primary);
}

/* Body prose — serif, academic */
.body-prose {
  font-family: var(--font-body);
  font-size: var(--text-lg);
  font-weight: 400;
  line-height: 1.75;
  color: var(--text-primary);
  max-width: 68ch;
}

/* Caption / secondary label */
.caption {
  font-family: var(--font-heading);
  font-size: var(--text-sm);
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: var(--text-secondary);
}

/* Code inline */
code {
  font-family: var(--font-mono);
  font-size: 0.9em;
  background: var(--bg-surface-2);
  padding: 0.1em 0.35em;
  border-radius: 3px;
  color: var(--math);
}
```

---

## 3. Spacing Scale

Based on a 4px base unit. All spacing values are multiples of 4px.

| Token | Value | Usage |
|-------|-------|-------|
| `--space-1` | 4px | Micro gaps (icon to label) |
| `--space-2` | 8px | Inline element spacing |
| `--space-3` | 12px | Component internal padding (tight) |
| `--space-4` | 16px | Standard internal padding |
| `--space-5` | 20px | Component external margin |
| `--space-6` | 24px | Section internal padding |
| `--space-8` | 32px | Grid gaps |
| `--space-10` | 40px | Card padding |
| `--space-12` | 48px | Section top/bottom padding |
| `--space-16` | 64px | Section divider gap |
| `--space-20` | 80px | Large section padding |
| `--space-24` | 96px | Hero vertical padding |
| `--space-32` | 128px | Full-bleed section height unit |

### Content Width Constraints

```css
--content-prose: 720px;    /* Long-form text columns */
--content-wide: 960px;     /* Two-column layouts, charts */
--content-full: 1280px;    /* Max container width */
--content-breakout: 1440px; /* Breakout visualizations */
```

---

## 4. Responsive Breakpoints

| Name | Min-width | Behavior |
|------|-----------|---------|
| `sm` | 640px | Single → dual column possible |
| `md` | 768px | Navigation sidebar appears |
| `lg` | 1024px | Full two-column layouts activate |
| `xl` | 1280px | Content max-width kicks in |
| `2xl` | 1536px | Breakout visualizations use extra space |

Mobile-first approach. All styles start mobile, expand with `@media (min-width: ...)`.

On mobile:
- 3D sphere replaced with static SVG diagram (Three.js not loaded)
- Side-by-side comparisons stack vertically
- Interactive sliders become simplified range inputs
- Sticky nav dots hidden; standard scroll used
- Code blocks scroll horizontally

---

## 5. Animation System

### Timing Variables

```css
--duration-fast: 150ms;
--duration-normal: 300ms;
--duration-slow: 500ms;
--duration-deliberate: 800ms;
--ease-out: cubic-bezier(0.16, 1, 0.3, 1);  /* Expo out — snappy, spring-like */
--ease-in-out: cubic-bezier(0.45, 0, 0.55, 1);
--ease-spring: cubic-bezier(0.34, 1.56, 0.64, 1);  /* Slight overshoot — spring physics */
```

### Entrance Animations

Elements animate in on scroll intersection. Use `IntersectionObserver` with threshold 0.15.

```css
/* Before: invisible, shifted down */
.animate-ready {
  opacity: 0;
  transform: translateY(20px);
  transition:
    opacity var(--duration-slow) var(--ease-out),
    transform var(--duration-slow) var(--ease-out);
}

/* After: visible */
.animate-visible {
  opacity: 1;
  transform: translateY(0);
}
```

Stagger children: each child delays by `index * 100ms` (cap at 600ms total).

### Interactive Elements

- Sliders: value updates with spring physics (simulate via cubic-bezier `--ease-spring`)
- Chart draw-in: SVG `stroke-dashoffset` animation over 800ms `--ease-out` on intersection
- BeforeAfter toggle: 300ms crossfade with `opacity` transition
- TheoremCard expand: `max-height` transition 400ms `--ease-out` (not `height: auto` — use
  JS to measure and set explicit max-height)
- 3D sphere: 0.003 rad/frame auto-rotation, 0.01 rad/frame on hover (lerp toward target)

### Reduced Motion

```css
@media (prefers-reduced-motion: reduce) {
  .animate-ready {
    opacity: 1;
    transform: none;
    transition: none;
  }
  /* Disable all transform animations */
  * {
    animation-duration: 0.01ms !important;
    transition-duration: 0.01ms !important;
  }
}
```

---

## 6. Component Specifications

### 6.1 TheoremCard

A collapsible card presenting a mathematical theorem with three sections.

**Dimensions:**
- Width: 100% of content column (max 720px in prose context)
- Collapsed height: ~80px (statement preview only)
- Expanded: auto (can be 300–600px depending on proof length)
- Border-radius: 8px
- Border: 1px solid `var(--border)` — changes to 1px solid `var(--accent)` when expanded
- Left border accent: 4px solid `var(--accent)` always present

**Structure:**
```
[ TheoremCard ]
├── header (always visible)
│   ├── pill label: "Theorem N" — font-heading, text-xs, accent color, uppercase
│   ├── statement: font-body italic, text-base, 2 lines max (clamp)
│   └── toggle button: "Show proof ↓" / "Hide ↑" — font-heading, text-sm, accent
├── body (collapsed by default)
│   ├── proof-section: "Proof sketch" heading + body text
│   ├── visual (optional): small inline chart or diagram
│   └── wolfram-row: WolframLink component + label text
└── footer (visible when expanded)
    └── "Verify in Wolfram Alpha →" — WolframLink button
```

**States:**
- Collapsed: body hidden, `max-height: 0; overflow: hidden`
- Expanded: body visible, card gets `--accent-glow` box-shadow `0 0 32px var(--accent-glow)`
- Hover (collapsed): background shifts to `var(--accent-subtle)`

**Background:** `var(--bg-surface)` with graph paper grid at 20% opacity

---

### 6.2 InteractiveSlider

Used for bit-width selector (1–4), conversation length (tokens), and VRAM calculator.

**Dimensions:**
- Container: 100% width, 72px height
- Track: full width, 4px height, background `var(--border)`
- Fill: left portion, 4px height, background `var(--accent)`
- Thumb: 20px × 20px circle, background `var(--accent)`, `box-shadow: 0 0 0 4px var(--accent-subtle)`
- Label area above: 28px height (current value displayed centered over thumb position)

**Visual design:**
- Track has tick marks at each valid step (rendered as 1px tall 4px wide rectangles below track)
- Step labels below track (e.g., "1-bit", "2-bit", "3-bit", "4-bit") at `text-xs` `var(--text-secondary)`
- Current value: `text-2xl` `font-heading` `var(--accent)` floating above thumb

**Interaction:**
- Thumb follows cursor with spring easing on release
- Connected visualization updates immediately (no debounce — pure client-side math)
- Keyboard: arrow keys move one step, Home/End jump to min/max

**Accessibility:**
- `role="slider"` `aria-valuemin` `aria-valuemax` `aria-valuenow` `aria-valuetext`
- Focus ring: 2px offset `var(--accent)` outline

---

### 6.3 BeforeAfterToggle

Two-state toggle for FP16 vs TQ-3bit comparisons.

**Dimensions:**
- Toggle control: 200px × 40px pill shape
- Left label: "FP16 baseline"
- Right label: "TQ-3bit"
- Slider indicator: pill-within-pill, 50% width, slides left/right
- Position: centered above the content it controls

**Visual design:**
- Container background: `var(--bg-surface-2)`
- Active indicator: background `var(--accent)`, color `#0d1117` (dark text on amber)
- Inactive text: `var(--text-secondary)`
- Border-radius: 100px (full pill)

**Content toggle:**
- Both states pre-rendered in DOM
- Inactive state: `opacity: 0; position: absolute; pointer-events: none`
- Active state: `opacity: 1; position: relative`
- Transition: 300ms crossfade

**Accessibility:**
- Rendered as `<button role="switch">` with `aria-checked`

---

### 6.4 VRAMBar

Horizontal stacked bar showing GPU memory allocation with labeled segments.

**Dimensions:**
- Full width of content column
- Bar height: 48px (desktop), 32px (mobile)
- Labels below bar (not inside — avoids text overflow at small widths)
- Total height including labels: ~120px

**Segments (Formation D, 96GB total):**
1. Model weights (largest segment) — color `#388bfd` (info blue)
2. KV cache (the variable segment TurboQuant shrinks) — color `var(--warning)` baseline, `var(--success)` compressed
3. Activations & overhead — color `var(--text-tertiary)`
4. Free headroom — color `var(--bg-hover)` with dashed border

**Labels:**
- Each segment: centered label if wide enough, otherwise a leader line to label outside
- Values in GB shown as `text-sm font-mono`
- Segment names as `text-xs font-heading uppercase text-secondary`

**Animation:**
- On BeforeAfterToggle switch: KV cache segment width animates over 600ms `--ease-out`
- Headroom segment expands as KV shrinks (the dramatic reveal)
- Numbers count up/down during animation

**Responsive:**
- On mobile: bar stacks vertically (horizontal segments become vertical proportional blocks)

---

### 6.5 ModelCard

Card representing one agent in the Formation D topology.

**Dimensions:**
- Width: 180px (desktop), full-width in topology flow
- Height: auto (~140px typical)
- Border-radius: 8px
- Padding: 16px
- Border: 1px solid `var(--border)`

**Structure:**
```
[ ModelCard ]
├── role pill: "ARCHITECT" — text-xs, uppercase, accent bg, dark text
├── model name: "Phi-4 14B AWQ" — text-sm, font-mono, text-secondary
├── port: ":8000" — text-xs, font-mono, text-tertiary
├── context: "16K ctx" — text-sm, font-heading
└── kv-size row:
    ├── "FP16:" 3.2 GB (text-sm, error/warning color)
    └── "TQ-3bit:" 0.6 GB (text-sm, success color)
```

**Role-to-color mapping (for role pill background):**
- architect: `#7c3aed` (purple)
- sapper: `#0369a1` (blue)
- auditor: `#b45309` (amber-dark)
- command: `#065f46` (green-dark)
- worker/reasoner/executor: `var(--bg-surface-2)` with border (neutral)
- researcher: `#831843` (rose-dark)

**Hover:** card elevates with `box-shadow: 0 8px 32px rgba(0,0,0,0.4)` and `translateY(-2px)`

---

### 6.6 WolframLink

Styled external link button to a Wolfram Alpha query.

**Dimensions:**
- Height: 32px
- Padding: 0 12px
- Border-radius: 6px

**Visual design:**
- Background: `rgba(255, 106, 0, 0.12)` (Wolfram's brand orange, tinted)
- Border: 1px solid `rgba(255, 106, 0, 0.3)`
- Text color: `#ff8c42`
- Icon: small "WA" monogram (12×12px, inline SVG) before text
- Text: `text-xs font-heading uppercase` "Explore in Wolfram Alpha →"

**Hover:**
- Background: `rgba(255, 106, 0, 0.2)`
- Border: `rgba(255, 106, 0, 0.5)`

**Accessibility:**
- `target="_blank" rel="noopener noreferrer"`
- `aria-label` includes the query description: "Explore Beta distribution in Wolfram Alpha (opens in new tab)"

---

### 6.7 MathBlock

A displayed (block-level) KaTeX formula with optional popover explanation.

**Dimensions:**
- Width: 100% of content column
- Padding: 24px 32px
- Border-radius: 8px
- Min-height: 64px

**Visual design:**
- Background: `var(--bg-surface)` with subtle left border `4px solid var(--math)`
- KaTeX font color: `var(--text-primary)` (KaTeX renders to this inheriting from CSS)
- Variable highlights: terms are color-coded using KaTeX `\color{}` macros:
  - Rotation matrices: `var(--accent)` (#f0a030)
  - Quantization levels: `var(--math)` (#2dd4bf)
  - Error terms: `var(--error)` (#f85149)
  - Distributions: `var(--success)` (#3fb950)

**"Explain this" trigger:**
- Small button: "?" — 24×24px circle, `var(--bg-hover)` background, `var(--text-secondary)` color
- Positioned top-right corner of MathBlock
- Opens a popover (tooltip-style, 280px wide) with plain-English explanation
- Popover uses font-body, text-sm, arrow pointing to "?" button

**Accessibility:**
- Formula has `aria-label` with text description of the equation
- Popover managed with `role="tooltip"` and `aria-describedby`

---

### 6.8 CodeBlock

Syntax-highlighted code with copy button. Powered by Prism.js or Shiki.

**Dimensions:**
- Width: 100% of content column (can breakout to 960px on wide screens)
- Padding: 20px 24px
- Border-radius: 8px
- Max-height: 400px with `overflow-y: auto` for long blocks

**Visual design:**
- Background: `#0d1117` (same as page base — monochromatic, code floats on page)
- Border: 1px solid `var(--border)`
- Top bar: 40px height with:
  - Left: language badge `text-xs font-mono var(--text-secondary)` e.g., "python", "yaml"
  - Right: copy button (16×16px clipboard icon + "Copy" label)
- Line numbers: `var(--text-tertiary)` in 32px gutter (optional, only for long blocks)

**Syntax theme** (custom, not default prism themes):
```css
.token.keyword     { color: #ff7b72; }  /* Python keywords — coral red */
.token.string      { color: #a5d6ff; }  /* Strings — light blue */
.token.number      { color: #79c0ff; }  /* Numbers — sky blue */
.token.comment     { color: var(--text-secondary); font-style: italic; }
.token.function    { color: var(--accent); }  /* Function names — amber */
.token.class-name  { color: #ffa657; }  /* Classes — orange */
.token.operator    { color: var(--math); }   /* Operators — teal */
.token.punctuation { color: var(--text-secondary); }
```

**Copy button behavior:**
- Click: content copies to clipboard, icon changes to checkmark for 2000ms, then reverts
- No toast notification — the button icon change is sufficient feedback

---

### 6.9 ProgressiveSection

Wrapper that shows simplified content by default with expandable math/detail section.

**Structure:**
```
[ ProgressiveSection ]
├── simple-content (always visible)
│   └── [any content — visual explanation, metaphor]
├── expand-trigger
│   └── button: "Show the math →" or "Show the proof →"
│       — text-sm font-heading accent color, no border
│       — chevron icon that rotates 180deg when expanded
└── expert-content (collapsed by default)
    ├── [technical content — theorems, formulas, derivations]
    └── WolframLink components
```

**Animation:**
- `max-height` transition: 500ms `--ease-out`
- Expanded expert-content gets subtle top border `1px solid var(--border)` with 16px padding-top
- "Show the math →" changes to "Hide math ↑" when expanded

---

## 7. Section-by-Section Layout

### Global Layout

```
[ Sticky Nav — right side, 100vh fixed ]
[ Main Content — full width, scrollable ]
[ Progress bar — top of viewport, 3px, accent color ]
```

**Sticky Nav:**
- Position: `fixed; right: 24px; top: 50%; transform: translateY(-50%)`
- On mobile (< 1024px): hidden
- 10 dots stacked vertically, 24px spacing
- Each dot: 8px circle, border `2px solid var(--text-tertiary)`
- Active section dot: 12px, filled `var(--accent)`, with `--accent-glow` pulse animation
- Hover: tooltip appears left of dot with section name (fade in 150ms)

---

### Section 1: Hero — "Making AI Remember More with Less"

**Height:** 100vh minimum

**Layout:**
```
[ full viewport ]
├── graph-paper background (full)
├── Three.js canvas (full background — subtle, not competing with text)
│   └── sphere: r≈0.4 viewport width, centered slightly right (55% from left)
├── content column (left 50% on desktop, full on mobile)
│   ├── pre-heading: "ICLR 2026 · Google Research" — caption style, amber
│   ├── headline: "Making AI Remember More with Less" — text-hero, font-heading, 700
│   ├── sub-headline: "TurboQuant compresses an LLM's working memory 5× with near-zero accuracy loss"
│   │   — text-xl, font-body, text-secondary
│   ├── spacer: 32px
│   ├── hook question: "What if you could run 5 more AI models on the same hardware?"
│   │   — text-2xl, font-body italic, accent color
│   └── scroll indicator (bottom center)
│       └── animated chevron-down bouncing loop, text-secondary "Scroll to explore"
```

**Three.js Sphere Details:**
- Background sphere, not foreground — `z-index: 0` with content at `z-index: 1`
- Sphere at 40% opacity (ghostly presence, not dominant)
- 200–400 dots rendered as `THREE.Points` — each dot is a vertex on the sphere surface
- Dots animate: slow rotation around Y axis at 0.003 rad/frame
- 10% of dots pulse (scale 1→2→1) on a staggered cycle suggesting "active" coordinates
- Color: `var(--accent)` at 60% opacity for dots, sphere wireframe in `var(--border)` at 30%
- On hover: rotation speed multiplies 3×, more dots activate (pulse)
- On mobile: replaced with a static SVG showing the sphere with labeled axes

**Scroll Indicator:**
- Position: `absolute; bottom: 32px; left: 50%; transform: translateX(-50%)`
- Three stacked chevrons, each at different opacity (1.0, 0.6, 0.3 from top to bottom)
- Animation: `translateY(0→8px)` loop, 1.5s ease-in-out, infinite
- Disappears after scrolling 100px

---

### Section 2: The Problem — "Why AI Memory is Expensive"

**Height:** auto (approximately 2× viewport)
**Background:** clean (no grid), `var(--bg-base)`

**Layout:**
```
[ Section ]
├── header (centered, 80px padding-top)
│   ├── section label: "THE PROBLEM" — caption
│   └── heading: "Why AI Memory is Expensive"
├── intro prose (centered, max 68ch)
│   └── 2–3 sentences explaining KV cache basics
├── main visualization (full content-wide)
│   ├── left panel (60%): "Memory Resource Monitor"
│   │   ├── 10 horizontal VRAMBar rows (one per Formation D model)
│   │   ├── each bar: model name + role pill on left, bar fill right
│   │   ├── bars show model weights (fixed) + KV cache (variable, reactive to slider)
│   │   └── bar color: blue for weights, warning-amber for KV, animated when filling
│   └── right panel (40%): Slider + Callout
│       ├── InteractiveSlider: "Conversation length (tokens)" — range 512 to 32768
│       ├── current value display: large font-mono number + "tokens"
│       ├── as slider increases: KV bars fill up, eventually turn red (overflow warning)
│       └── callout box (appears when any bar goes red):
│           "On a $50,000 GPU with 96GB memory, conversation memory alone consumes 9GB at 8K context"
│           — bg: error at 10% opacity, border: error, text: text-primary
└── bottom callout (centered, 40px margin-top)
    └── "TurboQuant shrinks the amber bars by 5× — without touching the blue."
        — text-xl, font-body italic, accent color
```

**Memory Resource Monitor:**
- 10 rows, 48px height each, 8px gap
- Row label: 120px wide, font-heading text-sm, model name + role pill
- Bar: fills remaining width
- Bar segments: weights (static blue fill, fixed %) + KV (dynamic amber fill, grows with slider)
- GPU total line: dashed line at 96GB mark spanning all bars
- Numbers: GB value at end of each bar

---

### Section 3: The Insight — "Random Rotation Makes Chaos Predictable"

**Height:** auto (approximately 2.5× viewport)
**Background:** graph paper grid, `var(--bg-base)`
**This section should be visually striking — the mathematical heart of the page.**

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "THE KEY INSIGHT"
│   └── heading: "Random Rotation Makes Chaos Predictable"
├── prose intro (max 68ch)
│   └── "Before rotation, coordinates of a high-dimensional vector are all different sizes.
│       After a Haar-distributed random rotation, something remarkable happens..."
├── main visualization (content-wide, ~600px tall)
│   ├── left half: Scatter Plot (before/after toggle)
│   │   ├── 500 random unit vectors in 2D projection
│   │   ├── "Before rotation" state: scattered, no clear shape
│   │   ├── "After rotation" state: same points, rotated — coordinates cluster around 0
│   │   └── InteractiveSlider: "Rotation angle" 0–360° — animates the transformation
│   └── right half: Histogram (updates in real-time with scatter)
│       ├── histogram of x-coordinates, 30 bins
│       ├── "Before" state: rough / inconsistent distribution
│       ├── "After" state: smooth bell curve emerging
│       └── overlaid theoretical curve: Beta((d-1)/2, (d-1)/2) in accent color
├── key insight callout
│   ├── accent-glow border box, centered, max 60ch
│   └── text (pull-quote size text-xl font-body italic):
│       "After rotation, every coordinate independently follows the same known distribution —
│        regardless of the original vector's values."
├── ProgressiveSection: "Show the math →"
│   └── expert-content:
│       ├── MathBlock: Beta distribution PDF formula with color-coded terms
│       ├── MathBlock: High-d Gaussian approximation N(0, 1/d) for dim ≥ 64
│       └── WolframLink: "Explore Beta((d-1)/2, (d-1)/2) →"
│           URL: https://www.wolframalpha.com/input?i=Beta+distribution+%28%28d-1%29%2F2%2C+%28d-1%29%2F2%29
└── dimension selector: "Dimension d = [slider 2-512]"
    └── watching it change: show how distribution sharpens from flat to tight gaussian at high d
```

---

### Section 4: The Grid — "Snapping to Optimal Points"

**Height:** auto (approximately 2× viewport)
**Background:** graph paper grid, `var(--bg-surface)`

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "THE QUANTIZER"
│   └── heading: "Snapping to Optimal Points"
├── prose intro (max 68ch)
│   └── Lloyd-Max explanation in plain English: "given a known distribution, what are the
│       best possible N categories to snap values into?"
├── main visualization (content-wide, ~500px tall)
│   ├── top: InteractiveSlider "Bit width" — 1 to 4, step 1, with "1-bit / 2-bit / 3-bit / 4-bit" labels
│   └── visualization canvas:
│       ├── x-axis: coordinate value range [-1, +1]
│       ├── background: bell curve (Beta/Gaussian) filled in surface-2 color
│       ├── vertical boundary lines: black, 1.5px — divides bell curve into N regions
│       │   (N = 2^bits — so 1-bit = 2 regions, 2-bit = 4, 3-bit = 8, 4-bit = 16)
│       ├── centroid dots: circle on x-axis at each centroid, accent color, 8px
│       ├── color-coded regions: alternating subtle fills so regions are distinguishable
│       └── MSE error: shaded area showing reconstruction error for each region
│           (error = spread within that region) — shrinks dramatically as bits increase
├── metrics row (3 stats, side by side)
│   ├── "Quantization levels: N" — large font-mono number, updates with slider
│   ├── "MSE Error: X.XXX" — large font-mono, decreases as bits increase, success color
│   └── "Compression: FP16 → X-bit (Nx savings)" — large font-mono, accent color
└── ProgressiveSection: "Show the math →"
    └── expert-content:
        ├── MathBlock: Lloyd-Max optimality conditions (centroid update rule)
        ├── MathBlock: MSE distortion formula
        └── WolframLink: "Lloyd-Max quantizer theory →"
            URL: https://www.wolframalpha.com/input?i=lloyd+max+quantizer+optimal+conditions
```

---

### Section 5: The Fix — "Correcting the Bias"

**Height:** auto (approximately 1.5× viewport)
**Background:** clean, `var(--bg-base)`

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "THE CORRECTION"
│   └── heading: "Correcting the Bias"
├── prose intro (max 68ch)
│   └── "MSE quantization for keys introduces a systematic bias in attention scores.
│       TurboQuantProd adds a 1-bit QJL correction to make estimates unbiased."
├── two-column comparison (content-wide)
│   ├── left column: "MSE-only (biased)"
│   │   ├── animated scatter plot: estimates drifting from true value
│   │   ├── x-axis: true inner product, y-axis: estimated inner product
│   │   ├── points: orange scatter, should be on diagonal but drift above
│   │   └── label: "Systematic error grows with sequence length"
│   └── right column: "MSE + QJL (unbiased)"
│       ├── animated scatter: estimates centered on diagonal
│       ├── same axes
│       ├── points: teal/success scatter, centered on y=x line
│       └── label: "Estimates are centered regardless of sequence length"
├── key insight callout (centered)
│   └── "The 1-bit QJL correction adds almost no storage (just 1 extra bit per key vector)
│       but eliminates the systematic drift that would compound over long contexts."
├── MathBlock: TurboQuantProd estimator formula
│   └── color-coded: MSE term (amber), QJL correction (teal), with "explain this →" popover
└── ProgressiveSection: "Show the math →"
    └── expert-content:
        ├── MathBlock: bias term derivation
        ├── MathBlock: QJL estimator definition
        └── WolframLink: "Johnson-Lindenstrauss lemma →"
            URL: https://www.wolframalpha.com/input?i=Johnson-Lindenstrauss+lemma+dimension+reduction
```

---

### Section 6: The Proof — "Near-Optimal by Mathematics"

**Height:** auto
**Background:** graph paper grid, `var(--bg-surface)`

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "THE GUARANTEES"
│   └── heading: "Near-Optimal by Mathematics"
├── prose intro (max 68ch)
│   └── "TurboQuant is not a heuristic. Three theorems bound its behavior."
├── theorem cards (stacked, full content-wide)
│   ├── TheoremCard #1: MSE Distortion Bound
│   │   ├── statement: "TurboQuantMSE achieves distortion within 2.7× of the information-
│   │   │   theoretic lower bound for any d ≥ 1."
│   │   ├── proof sketch: rotational symmetry argument, Lloyd-Max optimality, Beta CDF tight bound
│   │   ├── visual: bar chart comparing TQ MSE vs lower bound vs naive uniform quantizer
│   │   └── WolframLink: "Information-theoretic rate-distortion bound →"
│   ├── TheoremCard #2: Unbiasedness
│   │   ├── statement: "The TurboQuantProd estimator is unbiased:
│   │   │   E[⟨q̂_TQ(x), y⟩] = ⟨x, y⟩ for all x, y on the unit sphere."
│   │   ├── proof sketch: QJL estimator linearity, independence of rotation
│   │   ├── visual: before/after bias diagram (reference to Section 5)
│   │   └── WolframLink: "Unbiased estimator properties →"
│   └── TheoremCard #3: Lower Bound
│       ├── statement: "No scalar quantizer using b bits can achieve distortion less than
│       │   the information-theoretic lower bound. TurboQuant is within 2.7× of this."
│       ├── proof sketch: rate-distortion argument for continuous scalar sources
│       ├── visual: comparison bar chart with labeled methods
│       └── WolframLink: "Rate-distortion theory →"
│           URL: https://www.wolframalpha.com/input?i=rate+distortion+theory+gaussian+source
└── results summary bar chart
    ├── methods: "TurboQuant" | "Theoretical Limit" | "Uniform Quantizer" | "KIVI" | "KVQuant"
    ├── y-axis: relative MSE (lower = better), theoretical limit anchored at 1.0
    ├── TurboQuant bar: success-green, labeled "2.7× from limit"
    └── chart drawn in on scroll intersection
```

---

### Section 7: The Application — "10 LLMs on One GPU"

**Height:** auto (approximately 3× viewport — this is the richest section)
**Background:** clean, `var(--bg-base)`

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "HEKATON INTEGRATION"
│   └── heading: "10 LLMs on One GPU"
├── prose intro (max 68ch)
│   └── "Hekaton runs 10 language models on a single NVIDIA GH200 with 96GB of memory.
│       Without TurboQuant, long conversations push the system toward its limit."
├── Formation D topology visualization (content-wide, ~400px)
│   ├── horizontal flow: ModelCards connected by arrows
│   ├── primary lane (top): architect → researcher → sapper → auditor → sapper (loop arrow)
│   ├── secondary lane (bottom): sapper_2 → auditor_2 → sapper_2 (loop arrow)
│   ├── autonomy agents (right cluster): command, worker, reasoner, executor
│   ├── arrows: 2px lines, accent color, with arrowheads
│   ├── loop arrows: curved, dashed
│   └── each ModelCard shows: role, model family, port, context, KV sizes (FP16 + TQ-3bit)
├── BeforeAfterToggle: "FP16 Baseline" ↔ "TQ-3bit"
│   └── controls the VRAM waterfall chart below
├── VRAM waterfall chart (content-wide, ~300px)
│   ├── stacked horizontal chart (waterfall-style: models listed top to bottom)
│   ├── each row: model name + bar with segments [weights] [KV cache] [overhead]
│   ├── FP16 state: KV bars are large warning-amber
│   ├── TQ state: KV bars shrink to ~20% of original, success-green
│   ├── total line: "Total: X.X GB / 96 GB"
│   └── headroom bar at bottom: "Free: X GB" — grows visibly in TQ state
├── interactive calculator (centered, max 480px, surface card)
│   ├── heading: "What could you do with the freed memory?"
│   ├── InteractiveSlider: "Bit width" 1–4
│   ├── metrics update:
│   │   ├── "KV Cache: X.X GB total"
│   │   ├── "Compression: Xx savings"
│   │   └── "Memory freed: X.X GB"
│   └── three option cards (appear/highlight based on freed memory)
│       ├── option 1: "Double your context" — icon + explanation
│       │   activates when savings ≥ 4GB
│       ├── option 2: "Upgrade to 32B models" — icon + explanation
│       │   activates when savings ≥ 8GB
│       └── option 3: "Add 2 more agents" — icon + explanation
│           activates when savings ≥ 12GB
└── bottom callout
    └── TQ stats row: "87GB total | 9GB freed | 5.3× compression | 0.99+ cosine similarity"
        monospace, large, spaced out, accent color
```

**Option Cards Design:**
- 160px × 120px each, border-radius 12px
- Inactive: `--bg-surface`, `--border`, greyed text
- Active: border `var(--accent)`, background `var(--accent-subtle)`, full text
- Transition: 300ms with scale(1.02) spring on activation

---

### Section 8: The Results — "What We Measured"

**Height:** auto
**Background:** clean, `var(--bg-base)`

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "BENCHMARK RESULTS"
│   └── heading: "What We Measured"
├── four metric cards (2×2 grid on desktop, 1 column mobile)
│   ├── card 1: Cosine Similarity
│   │   ├── large number: "0.994" (3-bit, Phi-4 architect)
│   │   ├── label: "cosine similarity @ 3-bit"
│   │   ├── arc gauge: 240° arc, fill to 99.4%, success-green
│   │   └── sub-label: "near-perfect attention preservation"
│   ├── card 2: Compression Ratio
│   │   ├── large number: "5.3×"
│   │   ├── label: "compression at 3-bit"
│   │   └── sub-label: "FP16 → TQ-3bit KV cache"
│   ├── card 3: VRAM Freed
│   │   ├── large number: "9.2 GB"
│   │   ├── label: "freed across Formation D"
│   │   └── sub-label: "from 17.4 GB → 8.2 GB KV total"
│   └── card 4: Quantize Latency
│       ├── large number: "< 1%"
│       ├── label: "decode overhead"
│       └── sub-label: "rotation + quantize adds <0.3ms per token"
├── results table (content-wide)
│   ├── columns: Model | Head Dim | Bits | Cosine Sim | KV FP16 | KV TQ | Savings | Status
│   ├── 10 rows (one per Formation D agent)
│   ├── Status column: PASS (green pill) / TARGET (amber pill)
│   └── table: clean, alternating row backgrounds (base/surface), no extra borders
├── before/after VRAM comparison (two large bars, side by side)
│   ├── "Before TurboQuant: 17.4 GB KV cache"
│   ├── "After TurboQuant: 3.3 GB KV cache" — dramatic visual difference
│   └── annotation arrow: "5.3× smaller"
└── latency breakdown bar
    ├── segments: Prefill | Decode | TQ Overhead (tiny sliver at end)
    └── label under TQ sliver: "< 1% overhead"
```

**Metric Cards Design:**
- 220px × 180px
- Background: `var(--bg-surface)`
- Large number: `text-5xl font-heading font-700 success-green` (or accent for non-quality metrics)
- Numbers animate counting up on scroll intersection

---

### Section 9: The Code — "Try It Yourself"

**Height:** auto
**Background:** `var(--bg-surface)`

**Layout:**
```
[ Section ]
├── header
│   ├── section label: "IMPLEMENTATION"
│   └── heading: "Try It Yourself"
├── two-column layout (desktop: 50/50, mobile: stacked)
│   ├── left: Python usage example
│   │   ├── description: "Drop-in replacement for standard KV cache"
│   │   └── CodeBlock: Python
│   │       from research.turboquant.core import TurboQuantKVCache
│   │
│   │       # Initialize once per layer
│   │       cache = TurboQuantKVCache(
│   │           head_dim=128,
│   │           num_kv_heads=8,
│   │           bits=3,        # 1-4 bits supported
│   │           seed=42,
│   │       )
│   │
│   │       # During generation — shape: (num_kv_heads, seq_len, head_dim)
│   │       cache.append_kv(new_keys, new_values)
│   │       keys, values = cache.get_values()
│   └── right: Formation config snippet
│       ├── description: "Enable globally in precision-swarm.yaml"
│       └── CodeBlock: YAML
│           # config/formations/precision-swarm.yaml
│           turbo_quant:
│             enabled: true
│             key_bits: 3
│             value_bits: 3
│             seed: 42
│             apply_to:
│               - architect
│               - sapper
│               - auditor
│               - sapper_2
│               - auditor_2
├── vllm hook note (centered callout)
│   └── "vLLM integration via war-room-gh200 hook patches the KV allocator at startup."
│       + CodeBlock: bash (one-liner to activate)
│       HEKATON_FORMATION=precision-swarm HEKATON_TQ_BITS=3 ./scripts/gh200-deploy.sh $GH200_IP
└── links row (centered, 3 links)
    ├── [icon] "Paper (ICLR 2026)" → openreview.net link
    ├── [icon] "Hekaton Repo" → github link
    └── [icon] "Implementation Notes" → internal docs link
```

---

### Section 10: Footer — References & Deep Dives

**Height:** auto (~600px)
**Background:** `var(--bg-surface)` with subtle top border

**Layout:**
```
[ Footer ]
├── three-column grid (desktop), stacked (mobile)
│   ├── col 1: Paper & Citation
│   │   ├── heading: "Paper"
│   │   ├── full citation block (font-mono, text-sm, copyable)
│   │   └── DOI / OpenReview link button
│   ├── col 2: Wolfram Alpha Deep Dives
│   │   ├── heading: "Explore the Math"
│   │   ├── curated list of WolframLink components:
│   │   │   — Beta distribution Beta((d-1)/2, (d-1)/2)
│   │   │   — Lloyd-Max quantizer optimality conditions
│   │   │   — Johnson-Lindenstrauss dimension reduction
│   │   │   — Rate-distortion theory (Gaussian source)
│   │   │   — Haar measure on orthogonal group O(d)
│   │   │   — KV cache memory formula
│   │   └── note: "These links open Wolfram Alpha with pre-filled queries"
│   └── col 3: Built For
│       ├── heading: "Built For"
│       ├── Hekaton badge: small card with logo, "Hekaton Autonomous Dev Harness"
│       ├── "Formation D — Precision Swarm"
│       ├── "NVIDIA GH200 · 96GB · 10 Models"
│       └── link: "Learn more about Hekaton →"
├── divider
└── bottom bar
    ├── left: "TurboQuant — Zandieh, Daliri, Hadian, Mirrokni · ICLR 2026"
    ├── center: "Page by Hekaton · hekaton.your-domain.example.com"
    └── right: "Data · Privacy · Code"
```

---

## 8. Wolfram Alpha Link Registry

Pre-built URLs for the WolframLink components:

| Section | Label | URL |
|---------|-------|-----|
| Insight | Beta distribution | `https://www.wolframalpha.com/input?i=Beta+distribution+plot+a%3D%28d-1%29%2F2+b%3D%28d-1%29%2F2` |
| Grid | Lloyd-Max quantizer | `https://www.wolframalpha.com/input?i=optimal+quantizer+lloyd+max+algorithm` |
| Fix | Johnson-Lindenstrauss | `https://www.wolframalpha.com/input?i=Johnson-Lindenstrauss+lemma` |
| Proof T1 | Rate-distortion | `https://www.wolframalpha.com/input?i=rate+distortion+function+gaussian+source` |
| Proof T2 | Unbiased estimator | `https://www.wolframalpha.com/input?i=unbiased+estimator+variance` |
| Proof T3 | Lower bound | `https://www.wolframalpha.com/input?i=information+theoretic+lower+bound+compression` |
| Footer | Haar measure | `https://www.wolframalpha.com/input?i=Haar+measure+orthogonal+group` |

---

## 9. Navigation

### Section Dot Nav (desktop, right sidebar)

10 dots, one per section:

| # | Section | Dot label (tooltip) |
|---|---------|---------------------|
| 1 | Hero | "Overview" |
| 2 | The Problem | "The Problem" |
| 3 | The Insight | "Key Insight" |
| 4 | The Grid | "Quantizer" |
| 5 | The Fix | "Correction" |
| 6 | The Proof | "Guarantees" |
| 7 | The Application | "Hekaton" |
| 8 | The Results | "Results" |
| 9 | The Code | "Code" |
| 10 | Footer | "References" |

Active section: determined by IntersectionObserver on each section element (threshold 0.4).

### Progress Bar

- 3px bar at top of viewport
- `position: fixed; top: 0; left: 0; z-index: 100`
- Width tracks scroll position: `(scrollY / (documentHeight - windowHeight)) * 100%`
- Color: `var(--accent)`
- Transition: `width 100ms linear` (smooth but responsive)

---

## 10. Accessibility Checklist

The frontend builder must verify all items before shipping:

- [ ] All interactive elements reachable by Tab in logical order
- [ ] Focus indicators visible: 2px `var(--accent)` outline, 2px offset
- [ ] Color contrast: text on backgrounds ≥ 4.5:1 (WCAG AA)
  - `var(--text-primary)` #e6edf3 on `var(--bg-base)` #0d1117 → ratio: 14.5:1 (AAA)
  - `var(--accent)` #f0a030 on `var(--bg-base)` #0d1117 → ratio: 7.2:1 (AAA)
  - `var(--text-secondary)` #8b949e on `var(--bg-base)` #0d1117 → ratio: 4.6:1 (AA)
- [ ] `aria-label` on all icon-only buttons (copy, external links, "?")
- [ ] `alt` text on all informational images and SVG diagrams
- [ ] KaTeX formulas have `aria-label` with text description
- [ ] Sliders have `role="slider"` with `aria-valuemin/max/now/text`
- [ ] TheoremCards expanded state announced to screen readers (`aria-expanded`)
- [ ] ProgressiveSection expand/collapse announced (`aria-expanded` on trigger)
- [ ] Three.js canvas has `aria-label="3D visualization of random unit vectors on a sphere"`
  and a static fallback description below it
- [ ] `prefers-reduced-motion` fully respected (all animations disabled)
- [ ] `prefers-color-scheme` not needed (design is dark-only — this is intentional)
- [ ] Skip-to-main-content link at page top (visually hidden, visible on focus)

---

## 11. Technology Stack Recommendations

The frontend builder should use:

- **Framework:** Plain HTML + Vanilla JS (or Svelte if reactivity needed)
  - No React/Next.js overhead — this is a research page, not an app
  - If framework needed: SvelteKit for clean reactive components without bundler complexity
- **3D:** Three.js r160+ (CDN import, not npm)
- **Math:** KaTeX 0.16+ (CDN import)
- **Syntax highlighting:** Shiki (bundled, supports JetBrains Mono)
- **Animations:** CSS transitions + Web Animations API (no GSAP needed)
- **Charts:** D3.js v7 for histograms, scatter plots, bar charts
- **Build:** Vite (zero-config, fast HMR)
- **No UI component library** — all components built to this spec

---

## 12. File Structure Recommendation

```
webpage/
├── index.html
├── DESIGN_SPEC.md          (this file)
├── wireframe.html          (layout reference)
├── src/
│   ├── main.js             (entry point, section orchestration)
│   ├── styles/
│   │   ├── tokens.css      (all CSS custom properties from this spec)
│   │   ├── typography.css  (type styles)
│   │   ├── components.css  (component base styles)
│   │   └── sections.css    (section-specific layouts)
│   ├── components/
│   │   ├── TheoremCard.js
│   │   ├── InteractiveSlider.js
│   │   ├── BeforeAfterToggle.js
│   │   ├── VRAMBar.js
│   │   ├── ModelCard.js
│   │   ├── WolframLink.js
│   │   ├── MathBlock.js
│   │   ├── CodeBlock.js
│   │   └── ProgressiveSection.js
│   ├── sections/
│   │   ├── hero.js         (Three.js sphere init)
│   │   ├── problem.js      (resource monitor + slider)
│   │   ├── insight.js      (scatter + histogram)
│   │   ├── grid.js         (Lloyd-Max visualization)
│   │   ├── fix.js          (scatter comparison)
│   │   ├── proof.js        (theorem cards)
│   │   ├── application.js  (formation topology + calculator)
│   │   ├── results.js      (benchmark table + charts)
│   │   └── code.js         (code blocks)
│   └── data/
│       ├── formation-d.js  (model configs matching FORMATION_D_MODELS)
│       └── benchmark.js    (result data for charts)
└── public/
    └── favicon.ico
```

---

## 13. Key Implementation Notes for Frontend Builder

1. **Section IDs** must be: `#hero`, `#problem`, `#insight`, `#grid`, `#fix`, `#proof`,
   `#application`, `#results`, `#code`, `#footer` — used by nav dots and anchor links.

2. **KaTeX formulas** to render (approximate — confirm against paper):
   - Beta PDF: `f(x) = \frac{\Gamma(d/2)}{\sqrt{\pi}\,\Gamma((d-1)/2)} (1-x^2)^{(d-3)/2}`
   - Gaussian approx: `x_i \sim \mathcal{N}\!\left(0, \tfrac{1}{d}\right)`
   - Lloyd-Max centroid update: `c_k = \frac{\int_{b_{k-1}}^{b_k} x\,f(x)\,dx}{\int_{b_{k-1}}^{b_k} f(x)\,dx}`
   - TurboQuantProd estimator: `\hat{\langle x,y\rangle}_{TQ} = \hat{\langle x,y\rangle}_{MSE} + \hat{\Delta}_{QJL}`
   - MSE distortion bound: `D_{TQ} \leq 2.7 \cdot D^*_b`

3. **Formation D data** lives in `$PROJECT_ROOT/research/turboquant/benchmark.py`
   under `FORMATION_D_MODELS`. Copy the values to `src/data/formation-d.js` — do not fetch
   at runtime.

4. **Three.js sphere** uses Fibonacci sphere point distribution for uniform dot placement.
   Points rendered as `THREE.Points` with `THREE.BufferGeometry`. No external texture needed.

5. **Lloyd-Max codebook** is pre-computed in `$PROJECT_ROOT/research/turboquant/lloyd_max.py`.
   For the web visualization, implement a simplified JS version for d=128, bits=1-4, using the
   Gaussian approximation (d ≥ 64). Full precision not required — visual accuracy is sufficient.

6. **Mobile fallback priority**: interactive slider → static diagram is acceptable.
   Three.js → static SVG is required (Three.js must not load on mobile to save bandwidth/battery).
   All theorem cards and code blocks must work fully on mobile.

7. **Scroll performance**: use `IntersectionObserver` exclusively — never `scroll` event listeners
   for animation triggers. The one exception is the progress bar, which may use a throttled
   `scroll` listener (16ms minimum interval).
