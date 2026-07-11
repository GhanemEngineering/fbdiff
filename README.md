# fbdiff — Firmware Budget Diff

Compare flash/RAM usage between two ELF builds and output a Markdown report
ready to post as a Pull Request comment. Zero dependencies beyond binutils.

```
python3 fbdiff.py base.elf new.elf --flash-budget 262144 --ram-budget 65536
```

- Per-section totals (flash = .text+.rodata+.data, ram = .data+.bss)
- Per-symbol diff (new, removed, grown, shrunk)
- Budget thresholds with CI-friendly exit code (1 if exceeded)
- `--single` mode for one-ELF reports, `--json` for tooling
- Cross toolchains: `--toolchain arm-none-eabi-`

## CI example (GitHub Actions)

```yaml
- name: Firmware size check
  run: |
    python3 fbdiff.py artifacts/base.elf build/app.elf \
      --flash-budget 262144 --ram-budget 65536 > size-report.md
- name: Comment on PR
  uses: marocchino/sticky-pull-request-comment@v2
  with: { path: size-report.md }
```

Part of [FlashBudget](https://flashbudget.io) — the hosted version adds
history, trends, multi-target budgets and automatic PR comments.

MIT License.
