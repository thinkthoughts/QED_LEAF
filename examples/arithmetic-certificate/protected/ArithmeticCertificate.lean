namespace Example.ArithmeticCertificate

/-
  The protected specification: the same six constants and the three
  statements, with the proofs left open. No declarations are admitted.
-/
def costA : Nat := 10000000000
def costB : Nat := 5000000000
def costC : Nat := 2000000000
def costD : Nat := 1000000000
def costTotal : Nat := 17000000000
def costLimit : Nat := 20000000000

theorem costTotal_le_sum : costTotal ≤ costA + costB +
      costC + costD := sorry

theorem costTotal_le_limit : costTotal ≤ costLimit := sorry

theorem costC_nonnegative : 0 ≤ costC := sorry

end Example.ArithmeticCertificate
