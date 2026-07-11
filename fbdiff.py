#!/usr/bin/env python3
"""
fbdiff — Firmware Budget Diff
=============================

Compare la taille flash/RAM de deux fichiers ELF (build "base" vs build "PR")
et produit un rapport Markdown prêt à poster en commentaire de Pull Request.

C'est le cœur de FlashBudget (https://flashbudget.io), publié en CLI open
source. Le SaaS ajoute l'historique, les budgets, les alertes et le bot de PR.

Usage:
    fbdiff.py <base.elf> <new.elf> [options]
    fbdiff.py --single <new.elf>          # rapport sans comparaison

Options:
    --flash-budget BYTES   Taille flash totale du MCU (ex: 262144 pour 256K)
    --ram-budget BYTES     Taille RAM totale du MCU  (ex: 65536 pour 64K)
    --top N                Nombre de symboles affichés dans le diff (déf. 15)
    --toolchain PREFIX     Préfixe binutils (ex: arm-none-eabi-) ; par défaut
                           utilise nm/size natifs, qui lisent aussi les ELF
                           croisés dans la plupart des cas.
    --json                 Sortie JSON au lieu de Markdown (pour outillage)

Dépendances : uniquement binutils (nm, size). Python 3.8+, stdlib seulement.
"""

import argparse
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

# ---------------------------------------------------------------------------
# Modèle : quelles sections comptent dans quel budget
#
#   flash = .text (code) + .rodata (constantes) + .data (init values stockées
#           en flash puis copiées en RAM au boot)
#   ram   = .data (copie RAM) + .bss (zéro-init) + .noinit éventuel
#
# Classification par type de symbole nm :
#   T/t -> .text        R/r -> .rodata      D/d -> .data      B/b -> .bss
# ---------------------------------------------------------------------------

FLASH_TYPES = set("TtRrDd")   # code + const + valeurs init
RAM_TYPES = set("DdBb")       # data + bss

SECTION_OF = {
    "T": ".text", "t": ".text",
    "R": ".rodata", "r": ".rodata",
    "D": ".data", "d": ".data",
    "B": ".bss", "b": ".bss",
}


def run(cmd: list[str]) -> str:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, check=True
        ).stdout
    except FileNotFoundError:
        sys.exit(f"fbdiff: outil introuvable: {cmd[0]} (installe binutils "
                 f"ou passe --toolchain arm-none-eabi- etc.)")
    except subprocess.CalledProcessError as e:
        sys.exit(f"fbdiff: {' '.join(cmd)} a échoué:\n{e.stderr}")


def parse_symbols(elf: Path, nm: str) -> dict[str, tuple[str, int]]:
    """Retourne {nom_symbole: (section, taille)} via `nm --size-sort`."""
    out = run([nm, "--print-size", "--size-sort", "--radix=d", str(elf)])
    symbols: dict[str, tuple[str, int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue  # symboles sans taille
        _addr, size_s, typ, name = parts[0], parts[1], parts[2], parts[3]
        if typ not in SECTION_OF:
            continue
        symbols[name] = (SECTION_OF[typ], int(size_s))
    return symbols


def totals(symbols: dict[str, tuple[str, int]]) -> dict:
    by_section: dict[str, int] = defaultdict(int)
    for _name, (section, size) in symbols.items():
        by_section[section] += size
    flash = by_section[".text"] + by_section[".rodata"] + by_section[".data"]
    ram = by_section[".data"] + by_section[".bss"]
    return {"sections": dict(by_section), "flash": flash, "ram": ram}


def fmt_bytes(n: int, signed: bool = False) -> str:
    sign = "+" if (signed and n > 0) else ""
    if abs(n) >= 1024:
        return f"{sign}{n / 1024:.1f} KiB"
    return f"{sign}{n} B"


def budget_line(used: int, budget: int | None, label: str) -> str:
    if not budget:
        return ""
    pct = 100.0 * used / budget
    icon = "🔴" if pct > 100 else ("⚠️" if pct > 90 else "✅")
    return (f"| {label} budget | {fmt_bytes(used)} / {fmt_bytes(budget)} "
            f"| **{pct:.1f}%** {icon} |\n")


def diff_report(base_syms, new_syms, args) -> str:
    tb, tn = totals(base_syms), totals(new_syms)
    d_flash = tn["flash"] - tb["flash"]
    d_ram = tn["ram"] - tb["ram"]

    # Diff par symbole (ajoutés, supprimés, modifiés)
    deltas: list[tuple[int, str, str, int, int]] = []
    all_names = set(base_syms) | set(new_syms)
    for name in all_names:
        old = base_syms.get(name, (None, 0))[1]
        new = new_syms.get(name, (None, 0))[1]
        if old != new:
            section = (new_syms.get(name) or base_syms.get(name))[0]
            deltas.append((new - old, name, section, old, new))
    deltas.sort(key=lambda x: -abs(x[0]))

    arrow = lambda d: "🔺" if d > 0 else ("🔻" if d < 0 else "＝")

    md = ["## 📦 Firmware size report\n"]
    md.append("| | base | new | delta |")
    md.append("|---|---|---|---|")
    md.append(f"| **flash** (.text+.rodata+.data) | {fmt_bytes(tb['flash'])} "
              f"| {fmt_bytes(tn['flash'])} | **{fmt_bytes(d_flash, True)}** "
              f"{arrow(d_flash)} |")
    md.append(f"| **ram** (.data+.bss) | {fmt_bytes(tb['ram'])} "
              f"| {fmt_bytes(tn['ram'])} | **{fmt_bytes(d_ram, True)}** "
              f"{arrow(d_ram)} |")
    md.append("")

    if args.flash_budget or args.ram_budget:
        md.append("| budget | usage | status |")
        md.append("|---|---|---|")
        md.append(budget_line(tn["flash"], args.flash_budget, "flash").rstrip())
        md.append(budget_line(tn["ram"], args.ram_budget, "ram").rstrip())
        md.append("")

    if deltas:
        md.append(f"<details><summary>Top {min(args.top, len(deltas))} "
                  f"symbol changes ({len(deltas)} total)</summary>\n")
        md.append("| symbol | section | base | new | delta |")
        md.append("|---|---|---|---|---|")
        for d, name, section, old, new in deltas[: args.top]:
            state = "🆕" if old == 0 else ("🗑️" if new == 0 else "")
            md.append(f"| `{name}` {state} | `{section}` | {fmt_bytes(old)} "
                      f"| {fmt_bytes(new)} | {fmt_bytes(d, True)} |")
        md.append("\n</details>")
    else:
        md.append("_No symbol-level size changes._")

    md.append("\n---\n*generated by [fbdiff](https://flashbudget.io)*")
    return "\n".join(md)


def single_report(syms, args) -> str:
    t = totals(syms)
    md = ["## 📦 Firmware size report\n"]
    md.append("| section | size |")
    md.append("|---|---|")
    for sec in (".text", ".rodata", ".data", ".bss"):
        if sec in t["sections"]:
            md.append(f"| `{sec}` | {fmt_bytes(t['sections'][sec])} |")
    md.append(f"| **flash total** | **{fmt_bytes(t['flash'])}** |")
    md.append(f"| **ram total** | **{fmt_bytes(t['ram'])}** |")
    md.append("")
    if args.flash_budget or args.ram_budget:
        md.append("| budget | usage | status |")
        md.append("|---|---|---|")
        md.append(budget_line(t["flash"], args.flash_budget, "flash").rstrip())
        md.append(budget_line(t["ram"], args.ram_budget, "ram").rstrip())
    md.append("\n---\n*generated by [fbdiff](https://flashbudget.io)*")
    return "\n".join(md)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[2])
    p.add_argument("base", nargs="?", help="ELF de référence (branche cible)")
    p.add_argument("new", nargs="?", help="ELF de la PR")
    p.add_argument("--single", metavar="ELF",
                   help="rapport simple sans comparaison")
    p.add_argument("--flash-budget", type=int)
    p.add_argument("--ram-budget", type=int)
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--toolchain", default="",
                   help="préfixe binutils, ex: arm-none-eabi-")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()

    nm = args.toolchain + "nm"
    if args.toolchain and not shutil.which(nm):
        sys.exit(f"fbdiff: {nm} introuvable dans le PATH")

    if args.single:
        syms = parse_symbols(Path(args.single), nm)
        if args.json:
            print(json.dumps(totals(syms), indent=2))
        else:
            print(single_report(syms, args))
        return

    if not (args.base and args.new):
        p.error("il faut deux ELF (base new), ou --single ELF")

    base_syms = parse_symbols(Path(args.base), nm)
    new_syms = parse_symbols(Path(args.new), nm)

    if args.json:
        print(json.dumps({
            "base": totals(base_syms),
            "new": totals(new_syms),
        }, indent=2))
    else:
        report = diff_report(base_syms, new_syms, args)
        print(report)
        # Code retour 1 si un budget est explosé -> fait échouer la CI
        tn = totals(new_syms)
        if (args.flash_budget and tn["flash"] > args.flash_budget) or \
           (args.ram_budget and tn["ram"] > args.ram_budget):
            sys.exit(1)


if __name__ == "__main__":
    main()
