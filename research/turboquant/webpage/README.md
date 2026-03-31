# Research Illumination UI Kit

> Build interactive technical/scientific educational pages with this profile.
> Single-file HTML, no build step, deploys anywhere.

## Quick Start for Agents

You are building an educational visualization page. Follow this profile exactly.

### 1. Read the Profile

Read `FRONTEND_PROFILE.md` in this directory. It contains:
- Complete color system (CSS custom properties, copy-paste ready)
- Typography stack (Space Grotesk + Source Serif 4 + JetBrains Mono)
- Layout system (900px container, bordered glass panels, section structure)
- Component library (cards, theorem cards, code blocks, sliders, toggles)
- Animation system (scroll reveal, Three.js hero, reduced motion)
- Accessibility checklist (14 items, all required)
- Three-level content strategy (visual metaphor / algorithm steps / theorems)

### 2. Start From This Template

```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>YOUR TITLE</title>
  <meta name="description" content="YOUR DESCRIPTION" />
  <meta property="og:title" content="YOUR TITLE" />
  <meta property="og:description" content="YOUR DESCRIPTION" />
  <meta property="og:type" content="article" />

  <!-- Fonts -->
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700;800&family=Source+Serif+4:ital,wght@0,400;0,600;1,400&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet" />

  <!-- KaTeX (math rendering) — include if page has formulas -->
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css"
        integrity="sha384-n8MVd4RsNIU0tAv4ct0nTaAbDJwPJzDEaqSD1odI+WdtXRGWt2kTvGFasHpSy3SV"
        crossorigin="anonymous" />
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"
          integrity="sha384-XjKyOOlGwcjNTAIQHIpgOno0Ez8gy6EMlAqhWZVCi9nnU3NnJ2kq1aDEYscDAyA"
          crossorigin="anonymous"></script>
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/contrib/auto-render.min.js"
          integrity="sha384-+VBxd8+Xxz/AKhBIwfcp/sVE/RAMdTpXPVPkya+MNRJzSKm+8ye9n3TcmO0bKT2"
          crossorigin="anonymous"></script>

  <!-- D3.js (charts) — include if page has data visualizations -->
  <script src="https://d3js.org/d3.v7.min.js" crossorigin="anonymous"></script>

  <!-- Three.js (3D) — include if page has 3D hero/visualization -->
  <script src="https://unpkg.com/three@0.160.0/build/three.min.js" crossorigin="anonymous"></script>

  <style>
    /* Paste CSS custom properties from FRONTEND_PROFILE.md :root section */
    /* Paste base styles, typography, layout, components */
  </style>
</head>
<body>
  <a href="#main-content" class="skip-link">Skip to main content</a>

  <!-- Optional: reading progress bar -->
  <div class="progress-bar" aria-hidden="true">
    <div class="progress-fill"></div>
  </div>

  <!-- Optional: right-side nav dots -->
  <nav aria-label="Section navigation">
    <ul class="nav-dots">
      <li><a href="#section1" aria-label="Section 1"></a></li>
      <!-- ... -->
    </ul>
  </nav>

  <main id="main-content">
    <!-- HERO SECTION -->
    <section id="hero" class="hero">
      <canvas id="hero-canvas" aria-hidden="true"></canvas>
      <div class="hero-content">
        <h1>Your Title</h1>
        <p class="hero-subtitle">Your one-sentence hook</p>
      </div>
    </section>

    <!-- CONTENT SECTIONS -->
    <section id="section1">
      <div class="container">
        <div class="section-label">Section Name</div>
        <h2 class="reveal">Heading</h2>
        <p class="reveal">Body text...</p>

        <!-- Progressive disclosure -->
        <button class="math-toggle reveal" onclick="toggleMath(this)" aria-expanded="false">
          Show the math
        </button>
        <div class="math-content" style="display:none;">
          <div id="formula-1" role="math" aria-label="Description of formula"></div>
        </div>
      </div>
    </section>

    <!-- More sections... -->
  </main>

  <footer>
    <div class="container">
      <!-- Citation, links, credits -->
    </div>
  </footer>

  <script>
    // Paste JS from FRONTEND_PROFILE.md:
    // - IntersectionObserver for .reveal
    // - Three.js hero init (with CDN guard)
    // - D3.js chart functions (with CDN guard)
    // - KaTeX auto-render (with retry + fallback)
    // - toggleMath(), toggleTheorem(), copyCode()
    // - Visibility change handlers (pause animations)
  </script>
</body>
</html>
```

### 3. Mandatory Patterns

#### CDN Failure Guards
Every CDN library must have a guard. The page must not crash if a CDN is down.

```javascript
// Three.js
if (typeof THREE === 'undefined') {
  console.warn('Three.js not loaded — skipping 3D visualization');
  return;
}

// D3.js
if (typeof d3 === 'undefined') {
  console.warn('D3.js not loaded — skipping charts');
  return;
}

// KaTeX — retry with timeout
let katexRetries = 0;
function waitForKatex(cb) {
  if (typeof renderMathInElement !== 'undefined') { cb(); return; }
  if (++katexRetries > 100) { console.warn('KaTeX not loaded'); cb(); return; }
  setTimeout(() => waitForKatex(cb), 100);
}
```

#### Three.js Cleanup
Dispose resources on page unload and pause when tab is hidden:

```javascript
// Pause when hidden
document.addEventListener('visibilitychange', () => {
  if (document.hidden) cancelAnimationFrame(animId);
  else animate();
});

// Cleanup on unload
window.addEventListener('pagehide', () => {
  cancelAnimationFrame(animId);
  renderer.dispose();
  geometry.dispose();
  material.dispose();
});

// Don't load on mobile
if (window.innerWidth < 768) return;
```

#### Null Checks on DOM Queries
Every `getElementById` / `querySelector` result must be null-checked:

```javascript
const el = document.getElementById('my-element');
if (!el) return;  // Guard before accessing .style, .textContent, .classList
```

#### Accessibility
Every interactive element needs:
- `tabindex="0"` if not natively focusable
- `role="button"` on clickable divs
- `aria-expanded` on collapsible sections
- `aria-label` on form controls and icon-only buttons
- `onkeydown` handler for Enter/Space on custom buttons

### 4. Content Architecture

#### Section Template
Each section follows this pattern:

```
SECTION-LABEL  (uppercase, amber, with left-dash)
HEADING        (h2, Space Grotesk)
PROSE          (Source Serif 4, explains concept simply)
VISUALIZATION  (D3/Three.js, interactive)
SHOW-THE-MATH  (expandable, KaTeX formulas)
WOLFRAM-LINK   (deep-link button to explore the math)
```

#### Three Audience Levels
- **Level 1 (visible):** Visual metaphor + one-sentence explanation
- **Level 2 (visible):** Algorithm steps, code snippets, config
- **Level 3 (expandable):** Theorems, proofs, Wolfram Alpha links

### 5. Deployment

```bash
# Copy to nginx static dir
sudo cp webpage/index.html /var/www/YOUR-SITE/index.html
sudo chown www-data:www-data /var/www/YOUR-SITE/index.html

# Nginx config for static page (no auth)
location = / {
    auth_request off;
    root /var/www/YOUR-SITE;
    index index.html;
    add_header Cache-Control "public, max-age=3600";
}
```

### 6. Review Checklist

Run 3 review passes before publishing:

**Pass 1 — Code Quality (code-quality-engineer)**
- JS errors, null checks, memory leaks
- Three.js disposal, D3.js cleanup
- CDN failure guards
- Event listener cleanup

**Pass 2 — Frontend Polish (frontend-specialist)**
- Responsive at 480/768/1024/1440px
- Accessibility (ARIA, focus, keyboard, contrast)
- Animation performance (GPU-only properties)
- Reduced motion respect

**Pass 3 — Security + Completeness (secure-coding-advisor)**
- XSS vectors (innerHTML with user input?)
- CDN integrity (SRI hashes)
- External links (rel="noopener noreferrer")
- No placeholder text, no dead code
- Data accuracy against source of truth

---

## Reference Implementation

The TurboQuant page at `index.html` in this directory is the reference.
- 3,200 lines, 127KB, single file
- 10 interactive sections
- Three.js 3D sphere, D3.js charts, KaTeX formulas
- 47 issues caught and fixed in 3 review passes
- Live at https://hekaton.your-domain.example.com/

Use it as a starting point — copy the CSS custom properties, component patterns,
and JS utilities, then replace the content.

---

## Agent Spawn Prompt Template

When asking an agent to build a page using this profile:

```
Build a single-file HTML page at [PATH] explaining [TOPIC].

Read the frontend profile at:
  $PROJECT_ROOT/research/turboquant/webpage/FRONTEND_PROFILE.md

Follow it exactly for: colors, typography, layout, components, accessibility.
Reference implementation: $PROJECT_ROOT/research/turboquant/webpage/index.html

Tech: single HTML file, no build step. Three.js (3D hero), D3.js (charts),
KaTeX (math). All via CDN with failure guards.

Content sections: [LIST YOUR SECTIONS]
Three audience levels: visual metaphor, algorithm steps, expert proofs.

After building, request 3 review passes:
  Pass 1: code-quality-engineer (bugs, memory leaks, null checks)
  Pass 2: frontend-specialist (responsive, a11y, animation perf)
  Pass 3: secure-coding-advisor (XSS, SRI, completeness)
```
