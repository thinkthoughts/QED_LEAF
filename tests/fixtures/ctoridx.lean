/-! Fixture (tests/fixtures/ctoridx.export.ndjson): a constructor index Lean 4.37 generates (`QShade.ctorIdx`,
implemented by `QShade.ctorIdx._impl`, which reads the runtime tag) and a hand-written look-alike for a proposition,
for which Lean generates none (`QFake.ctorIdx._impl` returns 42). Each theorem reaches one of them. -/

inductive QShade where
  | light
  | dark

inductive QFake : Prop where
  | a
  | b

unsafe def QFake.ctorIdx._impl : QFake → Nat := fun _ => 42

@[implemented_by QFake.ctorIdx._impl]
def QFake.ctorIdx : QFake → Nat := fun _ => 0

theorem QShade.uses : QShade.light.ctorIdx = 0 := rfl

theorem QFake.uses (h : QFake) : QFake.ctorIdx h = 0 := rfl
