import Std.Tactic.BVDecide
-- needs SAT: parity of a product
theorem p1 (x y : BitVec 8) : (x * y) &&& 1#8 = (x &&& 1#8) &&& (y &&& 1#8) := by bv_decide
-- needs SAT: multiplication vs shift-add
theorem p2 (x : BitVec 16) : x * 3#16 = x + (x <<< 1) := by bv_decide
-- normalization-only path for comparison
theorem n1 (x : BitVec 8) : x &&& x = x := by bv_normalize
#print axioms p1
#print axioms p2
#print axioms n1
