namespace Example.ArithmeticCertificate

/-
  A small certificate in core Lean: six natural-number constants and three
  bounds on them, each closed by the kernel. No declarations are admitted.
-/
def costA : Nat := 10000000000
def costB : Nat := 5000000000
def costC : Nat := 2000000000
def costD : Nat := 1000000000
def costTotal : Nat := 17000000000
def costLimit : Nat := 20000000000

theorem costTotal_le_sum :
    costTotal ≤ costA + costB +
      costC + costD := by
  decide

theorem costTotal_le_limit : costTotal ≤ costLimit := by
  decide

theorem costC_nonnegative : 0 ≤ costC := Nat.zero_le _

end Example.ArithmeticCertificate
