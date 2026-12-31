/-! How many transistors on top of each other, for a chip and not for one cell.
A column of `H` transistors is 8 um wide and 4 * (H + 1) um tall. -/
namespace Height

def up (n H : Nat) : Nat := (n + H - 1) / H

/-! ## What holds for any chip -/

/-- Full columns: the taller the smaller. Area for each transistor is 32 (H + 1) / H. -/
theorem taller_is_smaller (H K : Nat) (h : H < K) : (K + 1) * H < (H + 1) * K := by
  rw [Nat.succ_mul, Nat.succ_mul, Nat.mul_comm K H]; omega

theorem up_spec (n H : Nat) (h : 0 < H) : n ≤ up n H * H ∧ up n H * H < n + H := by
  unfold up
  have a := Nat.div_add_mod (n + H - 1) H
  have b := Nat.mod_lt (n + H - 1) h
  have c := Nat.mul_comm H ((n + H - 1) / H)
  omega

theorem up_le (n H k : Nat) (h : 0 < H) (hk : n ≤ k * H) : up n H ≤ k := by
  have : up n H < k + 1 := by
    unfold up; rw [Nat.div_lt_iff_lt_mul h, Nat.succ_mul]; omega
  omega

/-- Columns when every block has its own. -/
def alone (H : Nat) (l : List Nat) : Nat := (l.map (up · H)).sum
/-- Columns when the blocks share them. -/
def shared (H : Nat) (l : List Nat) : Nat := up l.sum H

theorem sum_le_alone (H : Nat) (h : 0 < H) : ∀ l : List Nat, l.sum ≤ alone H l * H
  | [] => by simp [alone]
  | a :: l => by
    have x := (up_spec a H h).1; have y := sum_le_alone H h l
    simp only [alone, List.map_cons, List.sum_cons, Nat.add_mul] at *; omega

/-- Sharing never costs anything. -/
theorem shared_le_alone (H : Nat) (h : 0 < H) (l : List Nat) : shared H l ≤ alone H l :=
  up_le _ _ _ h (sum_le_alone H h l)

/-- And what the blocks lose by being alone is less than one column for each: it is the
number of blocks, not their size, that makes tall columns expensive. -/
theorem alone_le (H : Nat) (h : 0 < H) : ∀ l : List Nat, alone H l * H ≤ l.sum + l.length * (H - 1)
  | [] => by simp [alone]
  | a :: l => by
    have x := (up_spec a H h).2; have y := alone_le H h l
    simp only [alone, List.map_cons, List.sum_cons, List.length_cons, Nat.add_mul, Nat.one_mul] at *
    omega

/-! ## A Tiny Tapeout tile, 111.52 um tall -/

def rows (H : Nat) : Nat := 11152 / (400 * (H + 1))
/-- `a` columns of height H take no more of the tile than `b` of height K. -/
def noWorse (a H b K : Nat) : Prop := a * rows K ≤ b * rows H
instance (a H b K : Nat) : Decidable (noWorse a H b K) := inferInstanceAs (Decidable (_ ≤ _))
/-- the odd heights that fit -/
def heights : List Nat := [1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 23, 25]

/-! ## The sample, from the netlists in aicex, 2026-12-31: for each IP the nmos and the pmos of its blocks -/

def ips : List (List Nat × List Nat) := [
  ([8, 1, 10, 7], [64, 2, 28, 8]),
  ([42], [30]),
  ([13], [10]),
  ([13], [10]),
  ([3, 12], [13, 21]),
  ([1, 2, 12, 2], [10, 14, 10]),
  ([26], [30]),
  ([1, 2, 2, 2, 2, 1, 2], [10, 20, 20, 20, 20, 10, 20]),
  ([1, 4, 2, 4], [18, 23, 18]),
  ([7, 4, 1, 4, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 1, 1, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2], [9, 7, 7, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 1, 1, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2]),
  ([1, 4, 4, 11], [3, 4, 4, 11]),
  ([2, 7, 4], [9, 6, 6]),
  ([1, 11, 2, 2], [14, 10, 10]),
  ([4, 4, 4], [17, 17, 17]),
  ([34, 12, 12], [15, 8, 8]),
  ([13, 28], [4]),
  ([12], [8]),
  ([9, 2, 7, 3, 2, 7], [21, 3, 3, 1, 3, 3]),
  ([10, 3, 17], [5, 13, 4]),
  ([2, 3, 6, 14, 4], [11, 12, 14, 3]),
  ([3, 2, 8, 1, 1, 1, 1, 1, 1, 8, 1], [3, 9, 8, 8, 1, 1, 1, 1, 1, 1, 8, 1]),
  ([25, 18, 13], [23, 18, 34]),
  ([26, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 62, 8, 1, 1, 1, 1, 1, 1, 1, 1, 8, 1, 1, 1, 1, 1, 1, 1, 1], [41, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 13, 1, 1, 1, 1, 1, 1, 1, 1, 13, 1, 1, 1, 1, 1, 1, 1, 1]),
  ([6, 11], [5, 38]),
  ([7, 25, 14, 14], [28, 21, 8, 8]),
  ([10, 10], [9, 42])]
def total (f : Nat → List Nat → Nat) (H : Nat) : Nat := (ips.map (fun i => f H i.1 + f H i.2)).sum

/-- Shared columns, all the IPs: 11 is the best. -/
theorem eleven_shared : ∀ K ∈ heights, noWorse (total shared 11) 11 (total shared K) K := by decide +kernel
/-- 7 is within 2 % of it, and 5 within 4 %. -/
theorem seven_close : total shared 7 * rows 11 * 100 ≤ total shared 11 * rows 7 * 102 := by decide +kernel
theorem five_close : total shared 5 * rows 11 * 100 ≤ total shared 11 * rows 5 * 104 := by decide +kernel
/-- Every block alone: 3 is the best. -/
theorem three_alone : ∀ K ∈ heights, noWorse (total alone 3) 3 (total alone K) K := by decide +kernel

/-! ## rey_temp, all of it. In columns of 8 um:
transistors; bipolars, 8 x 8 um each; resistors, 16 x 4 um each, with a capacitor of 8 x 8 um above
each of them; the capacitors that are left -/

def reyTemp (n p : List Nat) (f : Nat → List Nat → Nat) (H : Nat) : Nat :=
  f H n + f H p + up 9 ((H + 1) / 2) + 2 * up 26 H
    + up (53 - 2 * up 26 H * ((H + 1) / 2)) ((H + 1) / 2)
def rn : List Nat := [7, 25, 14, 14]
def rp : List Nat := [28, 21, 8, 8]
/-- width that is used, in per mille of the 161 um in each row -/
def used (cols H : Nat) : Nat := cols * 8 * 1000 / (161 * rows H)

#eval heights.map (fun H => (H, rows H, total alone H, total shared H))
#eval heights.map (fun H => (H, used (reyTemp rn rp alone H) H, used (reyTemp rn rp shared H) H))
/-- the best height of each IP, shared: how many have K as one of their best -/
def best (i : List Nat × List Nat) : List Nat :=
  let c := fun H => shared H i.1 + shared H i.2
  heights.filter (fun H => heights.all (fun K => decide (noWorse (c H) H (c K) K)))
#eval heights.map (fun H => (H, (ips.filter (fun i => (best i).contains H)).length))
#print axioms eleven_shared
#print axioms alone_le
end Height
