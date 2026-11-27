# ReadSilo Fonts Registry

Automated WOFF2 font packaging pipeline and remote font manifest for **ReadSilo**.

- **Catalog endpoint (GitHub Pages):** `docs/v1/manifest.json`
- **Binary distribution:** Immutable per-pack **GitHub Releases** (`.zip` archives containing `.woff2`, `pack.json`, and upstream `OFL.txt` license files).
- **Bundled base fonts:** Built into the `bundled-app-fonts` workflow artifact (`dist/bundled/`) for embedding lightweight Latin reading fonts inside the app.

## Local Usage (Optional)

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/build_font_packs.py --target pilot --github-repo <owner>/readsilo-fonts
python scripts/validate_manifest.py