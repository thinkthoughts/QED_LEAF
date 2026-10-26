namespace RQCert.ReferenceCertificate

/-
  Kernel target matching the web-generated certificate shape. Values are
  probabilities scaled to parts per trillion. No declarations are admitted.
-/
def independentFaultTailPpt : Nat := 10000000000
def correlatedFaultBudgetPpt : Nat := 5000000000
def temporalFaultBudgetPpt : Nat := 2000000000
def measurementFaultBudgetPpt : Nat := 1000000000
def logicalUpperBoundPpt : Nat := 17000000000
def safetyThresholdPpt : Nat := 20000000000

theorem exported_union_bound :
    logicalUpperBoundPpt ≤ independentFaultTailPpt + correlatedFaultBudgetPpt +
      temporalFaultBudgetPpt + measurementFaultBudgetPpt := by
  decide

theorem policy_threshold : logicalUpperBoundPpt ≤ safetyThresholdPpt := by
  decide

theorem temporal_budget_nonnegative : 0 ≤ temporalFaultBudgetPpt := Nat.zero_le _

end RQCert.ReferenceCertificate
