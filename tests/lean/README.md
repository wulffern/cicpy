# Proofs

About matched transistors, and how tall a column should be. They are not a part
of `make test`. With Lean 4 installed (4.37.1 was used), and nothing else:

    lean Matched.lean
    lean Height.lean

| File | What it shows |
|:--|:--|
| `Matched.lean` | A pair with the halves mirrored is its own mirror image with A and B exchanged, the sides included. No placement with A beside B has fewer columns. |
| `Height.lean` | Separate blocks lose less than a column for each type of transistor. With shared columns, 11 transistors on top of each other is the best for a Tiny Tapeout tile, 7 is within 2 % and 5 within 4 %. |

They are about the rules, not about silicon: that mirrored metal gives equal
stress, and that area matters more than distance, are assumptions.
