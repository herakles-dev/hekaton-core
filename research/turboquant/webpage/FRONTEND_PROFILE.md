# Frontend Profile: Research Visualization UI

> Reusable design system for interactive technical/scientific educational pages.
> Proven on TurboQuant (https://hekaton.your-domain.example.com/) — 3,200 lines, 47 issues caught in 3 review passes.

---

## Identity

**Name:** Research Illumination
**Aesthetic:** Research journal meets interactive textbook
**Inspirations:** Distill.pub (typography + whitespace), 3Blue1Brown (visual intuition), Bartosz Ciechanowski (deep interactivity)
**Anti-patterns:** Corporate AI marketing, gradient-on-dark-blue, floating particles, "powered by AI" styling

---

## When to Use This Profile

- Technical explainer pages (algorithms, math, systems architecture)
- Research paper companions and interactive supplements
- Project landing pages for developer/researcher audiences
- Educational content serving multiple expertise levels (beginner to expert)
- Any page where mathematical formulas, data visualizations, and prose coexist

---

## Color System

### Dark Theme (Primary)

```css
:root {
  /* Backgrounds — 4-tier depth system */
  --bg-base:      #0d1117;    /* Page background */
  --bg-surface:   #161b22;    /* Cards, panels */
  --bg-surface-2: #1c2128;    /* Nested surfaces, code blocks */
  --bg-elevated:  #21262d;    /* Hover states, elevated elements */

  /* Text — 3-tier hierarchy */
  --text-primary:   #e6edf3;  /* Headings, body copy */
  --text-body:      #d0d7de;  /* Paragraph text (slightly softer than primary) */
  --text-secondary: #8b949e;  /* Captions, labels, metadata */
  --text-muted:     #484f58;  /* Placeholders, disabled text */

  /* Accent — Warm Amber (illumination, not corporate) */
  --accent:        #f0a030;
  --accent-dim:    rgba(240, 160, 48, 0.15);
  --accent-glow:   rgba(240, 160, 48, 0.35);
  --accent-subtle: rgba(240, 160, 48, 0.08);

  /* Math Highlight — Electric Teal (precision, computation) */
  --math:      #2dd4bf;
  --math-dim:  #1a9f8e;
  --math-glow: rgba(45, 212, 191, 0.12);

  /* Semantic */
  --green:  #3fb950;   /* PASS, success */
  --red:    #f85149;   /* FAIL, error, overflow */
  --yellow: #d29922;   /* Warning, marginal */
  --blue:   #388bfd;   /* Info, links, references */

  /* Structure */
  --border:        #30363d;
  --border-subtle: #21262d;
  --radius:    8px;
  --radius-lg: 16px;
  --shadow: 0 8px 32px rgba(0, 0, 0, 0.4);
}
```

### Why Amber, Not Blue
- Blue/cyan is overused in AI/tech branding — reads as corporate
- Amber evokes "chalkboard chalk" contrast, warmth of insight
- Excellent WCAG AA contrast on dark backgrounds (14.5:1 for primary text)
- Pairs naturally with teal for two-tone math highlighting

### Graph Paper Background
Subtle grid on `body::before` — reinforces "we're doing math" without overwhelming:

```css
body::before {
  content: '';
  position: fixed;
  inset: 0;
  background-image:
    linear-gradient(rgba(48, 54, 61, 0.4) 1px, transparent 1px),
    linear-gradient(90deg, rgba(48, 54, 61, 0.4) 1px, transparent 1px);
  background-size: 32px 32px;
  pointer-events: none;
  z-index: 0;
}
```

---

## Typography

### Font Stack

```css
/* Google Fonts — load with display=swap */
--font-heading: 'Space Grotesk', -apple-system, sans-serif;
--font-body:    'Source Serif 4', Georgia, serif;
--font-mono:    'JetBrains Mono', 'Fira Code', monospace;
```

| Font | Role | Why |
|------|------|-----|
| Space Grotesk | Headings, UI labels | Geometric sans with personality. Rounded terminals read approachable but rigorous. Better than Inter at large sizes. |
| Source Serif 4 | Body prose | Variable-weight serif with optical sizing. Academic default. Comfortable for multi-paragraph reading. |
| JetBrains Mono | Code, formulas, data | Clear at small sizes on dark backgrounds. Ligatures disabled (confuse operators for newcomers). |

### Scale

```css
html { font-size: 18px; }          /* Base — larger than default for readability */
body { line-height: 1.8; }         /* Generous — academic reading comfort */
p { font-size: 1.05rem; color: #d0d7de; margin-bottom: 1.25rem; }

h1 { font-size: clamp(2.2rem, 5vw, 4rem); font-weight: 800; }
h2 { font-size: clamp(1.6rem, 3vw, 2.5rem); }
h3 { font-size: clamp(1.2rem, 2vw, 1.6rem); }
```

### Key Principle
Body text is **serif** (academic feel), headings are **sans-serif** (modern geometric). This contrast signals "rigorous content, modern presentation."

---

## Layout

### Content Container

```css
.container {
  max-width: 900px;
  margin: 0 auto;
  padding: 0 2.5rem;
}

/* Bordered panel — content floats in glass containers */
section > .container {
  background: rgba(22, 27, 34, 0.6);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 3rem 2.5rem;
  backdrop-filter: blur(4px);
}
```

### Section Structure

```css
section {
  padding: 6rem 0;
  border-bottom: 1px solid var(--border);
}
```

Each section has a labeled header:
```html
<div class="section-label">The Problem</div>
<h2>Why AI Memory is Expensive</h2>
```

```css
.section-label {
  font-family: var(--font-heading);
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--accent);
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.section-label::before {
  content: '';
  width: 24px;
  height: 1px;
  background: var(--accent);
}
```

### Responsive Breakpoints

```css
/* Mobile first */
@media (max-width: 480px)  { /* Stack everything, no Three.js, touch targets 44px */ }
@media (max-width: 768px)  { /* Tablet: side-by-side → vertical, simplified charts */ }
@media (max-width: 1024px) { /* Small desktop: reduce padding */ }
/* 1440px+: content centers naturally via max-width */
```

---

## Components

### Card
```css
.card {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 1.5rem;
}

.card-accent {
  border-color: var(--accent-glow);
}
```

### Progressive Disclosure ("Show the math")
Simple explanation visible by default. Click to expand mathematical details.

```html
<button class="math-toggle" onclick="toggleMath(this)" aria-expanded="false">
  Show the math
</button>
<div class="math-content" style="display:none;">
  <!-- KaTeX formulas, proofs, derivations -->
</div>
```

### Theorem Card (Collapsible)
```html
<div class="theorem-card">
  <div class="theorem-header" role="button" tabindex="0" aria-expanded="false"
       onclick="toggleTheorem(this)" onkeydown="if(event.key==='Enter'||event.key===' ')toggleTheorem(this)">
    <h4>Theorem 1: MSE Distortion Bound</h4>
    <span class="toggle-icon">+</span>
  </div>
  <div class="theorem-body">
    <div class="theorem-statement"><!-- KaTeX --></div>
    <div class="theorem-explanation"><!-- Prose --></div>
    <a class="wolfram-link" href="..." target="_blank" rel="noopener noreferrer">
      Explore in Wolfram Alpha
    </a>
  </div>
</div>
```

### Code Block (with copy)
```css
.code-block {
  background: var(--bg-surface-2);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow-x: auto;
  position: relative;
}

.copy-btn {
  position: absolute;
  top: 0.75rem;
  right: 0.75rem;
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  color: var(--text-secondary);
  cursor: pointer;
  border-radius: var(--radius);
  padding: 0.35rem 0.6rem;
}
```

### Wolfram Alpha Link
```css
.wolfram-link {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  background: var(--accent-subtle);
  border: 1px solid var(--accent-dim);
  color: var(--accent);
  border-radius: var(--radius);
  padding: 0.5rem 1rem;
  font-family: var(--font-heading);
  font-size: 0.85rem;
  font-weight: 600;
  min-height: 44px;
}

.wolfram-link:hover {
  background: var(--accent-dim);
  text-decoration: none;
}
```

### Interactive Slider
```css
input[type="range"] {
  -webkit-appearance: none;
  width: 100%;
  height: 4px;
  background: var(--bg-overlay);
  border-radius: 2px;
  outline: none;
}

input[type="range"]::-webkit-slider-thumb {
  -webkit-appearance: none;
  width: 22px;
  height: 22px;
  background: var(--accent);
  border-radius: 50%;
  cursor: pointer;
}
```

---

## Animation System

### Scroll-Triggered Reveal
```css
.reveal {
  opacity: 0;
  transform: translateY(30px);
  transition: opacity 0.6s ease-out, transform 0.6s ease-out;
}

.reveal.visible {
  opacity: 1;
  transform: translateY(0);
}
```

```javascript
const observer = new IntersectionObserver((entries) => {
  entries.forEach(e => { if (e.isIntersecting) e.target.classList.add('visible'); });
}, { threshold: 0.15 });

document.querySelectorAll('.reveal').forEach(el => observer.observe(el));
```

### Three.js Hero Effect (Shrink on Scroll)
```javascript
// Shrink sphere over first 300px of scroll — visible immediately
function onScroll() {
  scrollProgress = clamp(window.scrollY / 300, 0, 1);
}

// In animation loop:
mat.opacity = lerp(0.85, 0, scrollProgress);
points.scale.setScalar(lerp(1, 0.3, scrollProgress));
```

### Reduced Motion
```css
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    transition-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    scroll-behavior: auto !important;
  }
}
```

---

## Tech Stack (Single-File, No Build)

| Library | CDN | Purpose |
|---------|-----|---------|
| Three.js r160 | `unpkg.com/three@0.160.0` | 3D hero visualization |
| D3.js v7 | `d3js.org/d3.v7.min.js` | Charts, distributions, interactive plots |
| KaTeX 0.16.9 | `cdn.jsdelivr.net/npm/katex@0.16.9` | LaTeX math rendering |
| Google Fonts | `fonts.googleapis.com` | Space Grotesk, Source Serif 4, JetBrains Mono |

**Why single-file HTML:**
- Opens in any browser (file:// or https://)
- No build step, no node_modules, no framework
- Easy to deploy (copy one file)
- Easy to version (diff one file)
- Agents can generate it in one Write call

**CDN Hardening:**
- KaTeX: SRI integrity hashes
- All CDNs: `crossorigin="anonymous"`
- Fallback guards: `if (typeof THREE === 'undefined') return;`

---

## Accessibility Checklist

- [x] Skip-to-content link (visible on focus)
- [x] `:focus-visible` outlines on all interactive elements
- [x] `aria-expanded` on collapsible sections
- [x] `aria-pressed` on toggle buttons
- [x] `aria-label` on form controls, nav, links
- [x] `role="math"` + `aria-label` on KaTeX blocks
- [x] `aria-hidden="true"` on decorative elements (canvas, SVG icons, dots)
- [x] Touch targets >= 44px
- [x] Color contrast WCAG AA (14.5:1 primary text, 7.2:1 accent)
- [x] `prefers-reduced-motion` fully respected
- [x] Keyboard navigation for all interactive elements
- [x] `rel="noopener noreferrer"` on all `target="_blank"` links
- [x] `lang="en"` on html element
- [x] Semantic heading hierarchy (h1 > h2 > h3, no skips)

---

## Three-Level Content Strategy

### Level 1: Visual Metaphor (Everyone)
- Hero animation, bar charts, toggle switches
- One-sentence explanations, no jargon
- "What if you could compress an AI's memory 5x?"

### Level 2: Algorithm Steps (Practitioners)
- Step-by-step walkthroughs with interactive controls
- Code snippets, configuration examples
- "How to enable TurboQuant in your vLLM setup"

### Level 3: Theorems & Proofs (Experts)
- Collapsible theorem cards with KaTeX
- Wolfram Alpha verification links
- Paper citations and information-theoretic bounds
- "Prove that the distortion is within 2.7x of optimal"

**Key pattern:** Each section shows Level 1 by default. "Show the math" expands to Level 2-3.

---

## Performance Budget

| Metric | Target |
|--------|--------|
| Total file size | < 150KB (excluding CDN) |
| First paint | < 1.5s |
| Three.js: only render when visible | IntersectionObserver or scroll guard |
| D3.js: debounce resize | 200ms |
| Animations: GPU-only properties | transform, opacity (no layout thrash) |
| Tab hidden: pause all | visibilitychange handler |

---

## File Organization (for agent reference)

```
webpage/
  index.html           # Complete page (CSS + JS + HTML in one file)
  DESIGN_SPEC.md        # Full design specification (49KB)
  FRONTEND_PROFILE.md   # This file — reusable across projects
  README.md             # How to build pages using this profile
  wireframe.html        # Layout reference with placeholder boxes
```
