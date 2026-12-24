# victory-vendor 36.9.2 — license note

The published npm package declares `MIT AND ISC` but ships **no LICENSE file**
(confirmed from the published package contents and metadata).

- The MIT side is the Victory project license: see `LICENSE-MIT-victory.txt` in this directory (upstream `FormidableLabs/victory` `LICENSE.txt`).
- The ISC side covers the vendored d3 modules (`d3-array`, `d3-color`, `d3-ease`, `d3-format`, `d3-interpolate`, `d3-path`, `d3-scale`, `d3-shape`, `d3-time`, `d3-time-format`, `d3-timer`, `internmap`): see `LICENSE-ISC-d3.txt` in this directory. The exact vendored-copy copyright years may differ. All 12 d3 modules are also separate runtime dependencies of the frontend, and their individual license texts are in the `licenses/npm/` part of this bundle.

Engineering notice collection only; not a legal opinion. See `THIRD_PARTY_NOTICES.md` in the bundle root for scope, obligations and gaps.
