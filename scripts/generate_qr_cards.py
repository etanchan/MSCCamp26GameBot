#!/usr/bin/env python3
"""
scripts/generate_qr_cards.py – Generate printable station QR cards (HTML) and token table.

Pure-stdlib compatible for printing the token/code table on the host.
Uses `segno` (when installed, e.g. inside Docker) to render printable SVG QR cards.

Usage:
  python3 scripts/generate_qr_cards.py
  python3 scripts/generate_qr_cards.py --bot-username MyBot --output qr_cards.html
"""
from __future__ import annotations

import argparse
import ast
import html
import io
import os
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.services.qr_tokens import make_qr_payload, make_short_code, make_station_token


LEVEL_STYLES = {
    1: {"label": "LEVEL 1", "color": "#2f9e44", "bg": "#ebf7ed"},
    2: {"label": "LEVEL 2", "color": "#c98a17", "bg": "#fdf5e2"},
    3: {"label": "LEVEL 3", "color": "#c0392b", "bg": "#fbeaea"},
}


def load_env_file(env_path: Path) -> dict[str, str]:
    """Parse key=value pairs from a .env file without external dependencies."""
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def load_stations_from_seed(seed_path: Path) -> list[str]:
    """Extract STATIONS list from scripts/seed.py via AST without importing sqlalchemy."""
    tree = ast.parse(seed_path.read_text(encoding="utf-8"), filename=str(seed_path))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "STATIONS" and node.value is not None:
                return list(ast.literal_eval(node.value))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "STATIONS":
                    return list(ast.literal_eval(node.value))
    raise RuntimeError(f"Could not find STATIONS list in {seed_path}")


def build_card_records(
    stations: list[str], bot_username: str, secret_key: str
) -> list[dict]:
    records: list[dict] = []
    for station_name in stations:
        for level_num in (1, 2, 3):
            token = make_station_token(station_name, level_num, secret_key=secret_key)
            short_code = make_short_code(station_name, level_num, secret_key=secret_key)
            payload = make_qr_payload(
                station_name,
                level_num,
                bot_username=bot_username,
                secret_key=secret_key,
            )
            records.append(
                {
                    "station_name": station_name,
                    "level_number": level_num,
                    "token": token,
                    "short_code": short_code,
                    "payload": payload,
                    "is_church_upgrade": station_name == "Church Upgrade",
                }
            )
    return records


def print_summary_table(records: list[dict]) -> None:
    station_w = max(len("Station"), max(len(r["station_name"]) for r in records))
    print()
    print(
        f"  {'Station':<{station_w}}  {'Lvl':>3}  {'Code':<7}  {'Token':<13}  QR Payload"
    )
    print(
        f"  {'-' * station_w}  {'-' * 3}  {'-' * 7}  {'-' * 13}  {'-' * 36}"
    )
    for r in records:
        print(
            f"  {r['station_name']:<{station_w}}  L{r['level_number']:<2}  "
            f"{r['short_code']:<7}  {r['token']:<13}  {r['payload']}"
        )
    print()


def render_html(records: list[dict], segno_mod) -> str:
    cards_html: list[str] = []
    for r in records:
        qr = segno_mod.make(r["payload"], error="m")
        buf = io.BytesIO()
        qr.save(
            buf,
            kind="svg",
            border=4,
            omitsize=True,
            xmldecl=False,
            svgclass="qr-svg",
            light="#ffffff",
        )
        svg_markup = buf.getvalue().decode("utf-8")

        lvl_style = LEVEL_STYLES[r["level_number"]]
        is_church = r["is_church_upgrade"]
        card_cls = "card church-card" if is_church else "card"
        subtitle = "Church Upgrade — Quiz Card" if is_church else "Ministry Station Card"

        cards_html.append(
            f"""
            <article class="{card_cls}" style="--lvl-color: {lvl_style['color']}; --lvl-bg: {lvl_style['bg']};">
              <div class="card-top">
                <div>
                  <div class="subtitle">{html.escape(subtitle)}</div>
                  <h2 class="station">{html.escape(r['station_name'])}</h2>
                </div>
                <span class="badge">{lvl_style['label']}</span>
              </div>
              <div class="qr-box">
                {svg_markup}
              </div>
              <div class="code-row">
                <span class="code-label">Fallback Code</span>
                <span class="code-value">{html.escape(r['short_code'])}</span>
              </div>
              <p class="instructions">
                Tap <strong>📷 Complete Station</strong> in Telegram to scan<br />
                (or type the code above directly into the chat)
              </p>
              <div class="meta-footer">Token: {html.escape(r['token'])}</div>
            </article>
            """.strip()
        )

    joined_cards = "\n".join(cards_html)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Station QR Cards — Build the Biggest Church</title>
  <style>
    @page {{
      size: A4;
      margin: 10mm;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: #f5f5f5;
      color: #1b2a39;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
    .page-header {{
      max-width: 900px;
      margin: 0 auto 14px;
      text-align: center;
      font-size: 13px;
      color: #556270;
    }}
    .grid {{
      max-width: 900px;
      margin: 0 auto;
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 14px;
    }}
    .card {{
      background: #ffffff;
      border: 2.5px solid var(--lvl-color);
      border-radius: 14px;
      padding: 14px 16px 10px;
      display: flex;
      flex-direction: column;
      align-items: center;
      text-align: center;
      break-inside: avoid;
      page-break-inside: avoid;
    }}
    .card.church-card {{
      border-color: #1b2a39;
      box-shadow: inset 0 0 0 2px #c08a2d;
    }}
    .card-top {{
      width: 100%;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 8px;
      text-align: left;
      margin-bottom: 8px;
    }}
    .subtitle {{
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: #6b7886;
    }}
    .church-card .subtitle {{
      color: #9a6c1d;
    }}
    .station {{
      margin: 2px 0 0;
      font-size: 19px;
      line-height: 1.15;
      color: #1b2a39;
    }}
    .badge {{
      flex: 0 0 auto;
      background: var(--lvl-bg);
      color: var(--lvl-color);
      border: 1.5px solid var(--lvl-color);
      border-radius: 999px;
      padding: 4px 10px;
      font-size: 12px;
      font-weight: 800;
      letter-spacing: 0.04em;
    }}
    .qr-box {{
      background: #ffffff;
      padding: 6px;
      margin: 4px 0 8px;
    }}
    .qr-svg {{
      width: 190px;
      height: 190px;
      display: block;
      shape-rendering: crispEdges;
    }}
    .code-row {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: #f4f6f8;
      border: 1px dashed #b9c3ce;
      border-radius: 8px;
      padding: 5px 12px;
      margin-bottom: 6px;
    }}
    .code-label {{
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      color: #5c6b7a;
    }}
    .code-value {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 18px;
      font-weight: 800;
      letter-spacing: 0.08em;
      color: #1b2a39;
    }}
    .instructions {{
      margin: 2px 0 6px;
      font-size: 12px;
      line-height: 1.35;
      color: #3a4a5c;
    }}
    .meta-footer {{
      width: 100%;
      text-align: right;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 10px;
      color: #8b97a4;
    }}
    @media print {{
      body {{
        background: #ffffff;
        padding: 0;
      }}
      .page-header {{
        display: none;
      }}
    }}
  </style>
</head>
<body>
  <div class="page-header">
    Print on matte paper (A4, 2 cards per row). Keep Secret Key unchanged between generating cards and running the camp bot.
  </div>
  <main class="grid">
    {joined_cards}
  </main>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    env_values = load_env_file(PROJECT_ROOT / ".env")
    default_bot_username = (
        os.environ.get("BOT_USERNAME") or env_values.get("BOT_USERNAME", "")
    ).strip().lstrip("@")
    default_secret_key = (
        os.environ.get("SECRET_KEY")
        or env_values.get("SECRET_KEY")
        or "change-me-in-production"
    )

    parser = argparse.ArgumentParser(
        description="Generate deterministic station QR cards and fallback codes."
    )
    parser.add_argument(
        "--bot-username",
        default=default_bot_username,
        help="Telegram bot username without @ (optional; builds t.me deep-link URLs).",
    )
    parser.add_argument(
        "--secret-key",
        default=default_secret_key,
        help="SECRET_KEY used to derive deterministic HMAC tokens.",
    )
    parser.add_argument(
        "--output",
        default=str(PROJECT_ROOT / "qr_cards.html"),
        help="Output HTML file path (default: qr_cards.html in project root).",
    )
    parser.add_argument(
        "--no-html",
        action="store_true",
        help="Only print the token/code table without writing an HTML file.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stations = load_stations_from_seed(PROJECT_ROOT / "scripts" / "seed.py")
    records = build_card_records(stations, args.bot_username, args.secret_key)
    print_summary_table(records)

    if not args.bot_username:
        print(
            "Note: BOT_USERNAME is empty — QR codes contain raw st_... tokens "
            "(works with the in-Telegram scanner). Set BOT_USERNAME in .env or pass "
            "--bot-username to also support external phone camera deep links."
        )

    if args.no_html:
        return 0

    try:
        import segno
    except ImportError:
        print(
            "\nWarning: 'segno' is not installed in this Python environment, so HTML QR cards were not generated.\n"
            "Install it with `pip install segno` or run inside Docker:\n"
            "  docker compose exec mylc-bot python scripts/generate_qr_cards.py"
        )
        return 0

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_html(records, segno), encoding="utf-8")
    print(f"✅ Wrote {len(records)} printable QR cards to: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
