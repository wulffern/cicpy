/-! Placement of matched transistors in columns of height `H`. `DiffPair` in
src/cicpy/sidecar.py is `mirrored` with P = 1, for `mirror_image`. The first part
has A and B in the same orientation, and `sides_differ` is why it was not chosen.
A position is (column, row). Column width 8 um, a row 4 um, two taps of 2 um. -/
namespace Matched

/-! ## The grid -/

/-- A tapped column is a whole number of 8 um squares exactly when `H` is odd. -/
theorem grid (H : Nat) : 8 ∣ 4 * H + 2 * 2 ↔ H % 2 = 1 := by omega

/-! ## The pair: unit `i` of A in column 2(i/H), that of B in the next one -/

def posA (H i : Nat) : Nat × Nat := (2 * (i / H), i % H)
def posB (H i : Nat) : Nat × Nat := (2 * (i / H) + 1, i % H)
/-- n / H, rounded up -/
def up (n H : Nat) : Nat := (n + H - 1) / H

/-- Every unit of A has its unit of B beside it, in the same row. -/
theorem neighbours (H i : Nat) :
    (posB H i).1 = (posA H i).1 + 1 ∧ (posB H i).2 = (posA H i).2 := ⟨rfl, rfl⟩

theorem in_column (H i : Nat) (h : 0 < H) : (posA H i).2 < H ∧ (posB H i).2 < H :=
  ⟨Nat.mod_lt _ h, Nat.mod_lt _ h⟩

/-- No two units on the same place. -/
theorem no_overlap (H i j : Nat) : posA H i ≠ posB H j ∧
    (posA H i = posA H j → i = j) ∧ (posB H i = posB H j → i = j) := by
  have key : i / H = j / H → i % H = j % H → i = j := fun a b => by
    rw [← Nat.div_add_mod i H, ← Nat.div_add_mod j H, a, b]
  refine ⟨?_, ?_, ?_⟩ <;> intro h <;> simp only [posA, posB, Prod.mk.injEq] at h
  · omega
  · exact key (by omega) h.2
  · exact key (by omega) h.2

/-- One gate net in a column: A in the even ones, B in the odd ones. -/
theorem one_gate (H i j : Nat) : (posA H i).1 % 2 = 0 ∧ (posB H j).1 % 2 = 1 := by
  simp only [posA, posB]; omega

/-- It fits in 2 * up n H columns, for any number of units n. -/
theorem fits (H n i : Nat) (h : 0 < H) (hi : i < n) : (posB H i).1 < 2 * up n H := by
  have : i / H < up n H := by
    unfold up
    rw [Nat.div_lt_iff_lt_mul h]
    have a := Nat.div_add_mod (n + H - 1) H
    have b := Nat.mod_lt (n + H - 1) h
    have c := Nat.mul_comm H ((n + H - 1) / H)
    omega
  simp only [posB]; omega

/-! ## No placement needs fewer columns -/

theorem pigeon : ∀ (m n : Nat) (f : Nat → Nat), (∀ i, i < n → f i < m) →
    (∀ i j, i < n → j < n → f i = f j → i = j) → n ≤ m
  | 0, n, f, hb, _ => by
      cases n with
      | zero => omega
      | succ k => exact absurd (hb 0 (by omega)) (by omega)
  | m + 1, n, f, hb, hi => by
      cases n with
      | zero => omega
      | succ k =>
        -- take out unit k, and move the one that has the last place to its place
        have := pigeon m k (fun i => if f i = m then f k else f i)
          (fun i h => by
            have a := hb i (by omega); have b := hb k (by omega)
            by_cases e : f i = m
            · have : f k ≠ m := fun c => by
                have := hi i k (by omega) (by omega) (by omega); omega
              simp only [e, ite_true]; omega
            · simp only [e, ite_false]; omega)
          (fun i j h1 h2 e => by
            by_cases a : f i = m <;> by_cases b : f j = m <;> simp only [a, b, ite_true, ite_false] at e
            · exact hi i j (by omega) (by omega) (by omega)
            · have := hi k j (by omega) (by omega) e; omega
            · have := hi i k (by omega) (by omega) e; omega
            · exact hi i j (by omega) (by omega) e)
        omega

/-- Any placement of n side by side pairs in P double columns has n ≤ P * H,
so P is at least up n H, which `fits` reaches. -/
theorem fewest (H n P : Nat) (h : 0 < H) (c r : Nat → Nat)
    (hc : ∀ i, i < n → c i < P) (hr : ∀ i, i < n → r i < H)
    (inj : ∀ i j, i < n → j < n → c i = c j → r i = r j → i = j) : up n H ≤ P := by
  have hn : n ≤ P * H := pigeon (P * H) n (fun i => c i * H + r i)
    (fun i hi => by
      have a := hc i hi; have b := hr i hi
      calc c i * H + r i < c i * H + H := by omega
        _ = (c i + 1) * H := by rw [Nat.succ_mul]
        _ ≤ P * H := Nat.mul_le_mul_right H a)
    (fun i j hi hj e => by
      have a := hr i hi; have b := hr j hj
      have hd : ∀ x y, y < H → (x * H + y) / H = x := fun x y hy => by
        rw [Nat.mul_comm, Nat.mul_add_div h, Nat.div_eq_of_lt hy]; rfl
      have e1 : c i = c j := by rw [← hd (c i) _ a, ← hd (c j) _ b]; exact congrArg (· / H) e
      have e' : c i * H + r i = c j * H + r j := e
      rw [e1] at e'
      exact inj i j hi hj e1 (by omega))
  unfold up
  have : (n + H - 1) / H < P + 1 := by
    rw [Nat.div_lt_iff_lt_mul h, Nat.succ_mul]; omega
  omega

/-! ## Wires. A gate wire is a straight one, on a lane beside the column -/

structure Wire where
  net : Nat
  lane : Nat
  low : Nat
  high : Nat
def short (a b : Wire) : Prop :=
  a.net ≠ b.net ∧ a.lane = b.lane ∧ a.low ≤ b.high ∧ b.low ≤ a.high

/-- A, B, A up a column: the two gate wires can not have the same lane. -/
theorem interleaved_needs_two (a b : Wire) (hn : a.net ≠ b.net) (row : Nat)
    (h1 : a.low < row) (h2 : row < a.high) (h3 : b.low ≤ row) (h4 : row ≤ b.high)
    (ok : ¬ short a b) : a.lane ≠ b.lane := fun e => ok ⟨hn, e, by omega, by omega⟩

/-! ## What stands above and below: the same for A and B -/

inductive Unit' | a | b | other (n : Nat) deriving DecidableEq
def swap : Unit' → Unit' | .a => .b | .b => .a | .other n => .other n
/-- Double column p, with the pieces `rest` in the rows that the pair does not take. -/
def content (H n : Nat) (rest : Nat → Unit') (odd : Bool) (p r : Nat) : Unit' :=
  if p * H + r < n then (if odd then .b else .a) else rest r
theorem same_above_below (H n p r : Nat) (rest : Nat → Unit') (hr : ∀ r, swap (rest r) = rest r) :
    content H n rest true p r = swap (content H n rest false p r) := by
  unfold content; split
  · rfl
  · exact (hr r).symm

/-- To the sides it can NOT be the same for both, however the columns are ordered:
in a row that ends, not every A can have B to its right while every B has A. -/
theorem sides_differ (col : Nat → Unit') (N i : Nat) (hi : col i = .a)
    (ends : ∀ k, N ≤ k → col k ≠ .a ∧ col k ≠ .b)
    (ha : ∀ k, col k = .a → col (k+1) = .b) : ¬ ∀ k, col k = .b → col (k+1) = .a := by
  intro hb
  have : ∀ k, col (i + k) = .a ∨ col (i + k) = .b := by
    intro k
    induction k with
    | zero => exact .inl hi
    | succ k ih => cases ih with
      | inl h => exact .inr (ha _ h)
      | inr h => exact .inl (hb _ h)
  cases this N with
  | inl h => exact (ends (i + N) (by omega)).1 h
  | inr h => exact (ends (i + N) (by omega)).2 h

/-! ## B mirrored: column c of A is column 2P-1-c of B, and the cell is turned over -/

/-- A in the left half, B in the right half as its mirror image. -/
def mirrored (H n P : Nat) (rest : Nat → Unit') (c r : Nat) : Unit' :=
  if c < P then (if c * H + r < n then .a else rest r)
  else if c < 2 * P then (if (2 * P - 1 - c) * H + r < n then .b else rest r)
  else .other 0
/-- true for a cell that is turned over -/
def turned (P c : Nat) : Bool := decide (P ≤ c)

/-- The whole block, sides included, is its own mirror image with A and B swapped. -/
theorem mirror_image (H n P c r : Nat) (rest : Nat → Unit')
    (hr : ∀ r, swap (rest r) = rest r) (hc : c < 2 * P) :
    mirrored H n P rest (2 * P - 1 - c) r = swap (mirrored H n P rest c r) ∧
    turned P (2 * P - 1 - c) = !turned P c := by
  constructor
  · unfold mirrored
    by_cases h : c < P
    · have h1 : ¬ 2 * P - 1 - c < P := by omega
      have h2 : 2 * P - 1 - c < 2 * P := by omega
      have h3 : 2 * P - 1 - (2 * P - 1 - c) = c := by omega
      simp only [h, h1, h2, h3, ite_true, ite_false]
      split
      · rfl
      · exact (hr r).symm
    · have h1 : 2 * P - 1 - c < P := by omega
      simp only [h, h1, hc, ite_true, ite_false]
      split
      · rfl
      · exact (hr r).symm
  · unfold turned
    by_cases h : P ≤ c
    · have : ¬ P ≤ 2 * P - 1 - c := by omega
      simp [h, this]
    · have : P ≤ 2 * P - 1 - c := by omega
      simp [h, this]

/-! ## The height, for a Tiny Tapeout tile of 111.52 um, in 0.01 um -/

def rowsInTile (H : Nat) : Nat := 11152 / (400 * (H + 1))
def tall (H : Nat) : Nat := H * rowsInTile H

theorem seven_is_best_to_nine : ∀ H, H < 10 → H % 2 = 1 → tall H ≤ tall 7 := by decide
theorem eleven_is_better : tall 7 < tall 11 := by decide

/-! ## The sample, from the netlists in aicex, 2026-12-31: units on each side of the
pairs, and in all of each mirror -/
def pairs : List Nat := [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 5, 5, 5, 8, 8, 10, 20]
def mirrors : List Nat := [2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 6, 6, 6, 6, 6, 6, 6, 7, 7, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 9, 11, 11, 11, 11, 11, 12, 12, 12, 13, 15, 19, 21, 32]
def fit (H extra : Nat) (l : List Nat) : Nat := (l.filter (fun n => n + extra ≤ H)).length
def wasted (H : Nat) : Nat := (pairs.map (fun n => 2 * (up n H * H - n))).sum
#eval [3,5,7,9,11].map (fun H => (H, tall H, fit H 0 pairs, fit H 1 pairs, fit H 0 mirrors))
#eval (pairs.length, mirrors.length)

#print axioms mirror_image
#print axioms fewest
#print axioms fits
#print axioms sides_differ
#print axioms no_overlap
#print axioms seven_is_best_to_nine
end Matched
