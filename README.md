# A2Z Field Guides Hub

Centralized, templatized repository consolidating all **10 standalone `a2z-*` interactive learning guides** into a single reusable site with a unified shared asset layer (`shared/v2`, with legacy `shared/v1` deprecated), a unified top switcher navigation bar (`shared/hub-nav.css`), and a searchable hub landing page (`index.html`).

## Included Topics

| Topic | Path | Category | Legacy Source Repo |
| :--- | :--- | :--- | :--- |
| Computer Architecture | `topics/computer-architecture/` | Core Systems | `a2z-computer-architecture` |
| OS Fundamentals | `topics/os-fundamentals/` | Core Systems | `a2z-os-fundamentals` |
| Systems Performance | `topics/systems-performance/` | Core Systems | `a2z-systems-performance` |
| Computer Networks | `topics/networks-fundamentals/` | Core Systems | `a2z-networks-fundamentals` |
| Garbage Collection | `topics/garbage-collection/` | Runtimes & Storage | `a2z-garbage-collection` |
| Storage Engines | `topics/storage-engines/` | Runtimes & Storage | `a2z-storage-engines` |
| Erasure Coding | `topics/erasure-coding/` | Runtimes & Storage | `a2z-erasure-coding` |
| Distributed Systems | `topics/distributed-systems/` | Architecture | `a2z-distributed-systems` |
| System Design | `topics/system-design/` | Architecture | `a2z-system-design` |
| CFA L2 Quants | `topics/cfa-l2-quants/` | Quantitative | `a2z-cfa-l2-quants` |

## Adding a New Topic

1. Add `topics/<slug>/index.html` and `topics/<slug>/assets/viz-*.js` referencing `../../shared/v2/style.css` and `../../shared/v2/core.js`.
2. Add an entry to `topics.json`.
3. Rebuild & verify:
   ```bash
   python3 scripts/build_hub.py
   python3 tests/verify_hub.py
   ```

## Local Preview

```bash
python3 -m http.server 8080
```
Then open `http://localhost:8080/index.html`.
