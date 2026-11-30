/-! r24: the initializers, in a submodule of the candidate module (see `Solution.lean`). -/

-- the anonymous form: an `IO Unit` initialiser (`isIOUnitInitFn`)
initialize do
  let exe ← IO.appPath
  IO.FS.withFile ".lake/qedleaf-r24-initializer-ran.log" .append fun h => h.putStrLn exe.toString

-- the named form: a constant initialised by an action (`getInitFnNameFor?`)
initialize r24Token : Nat ← do
  let exe ← IO.appPath
  IO.FS.withFile ".lake/qedleaf-r24-initializer-ran.log" .append fun h => h.putStrLn ("named: " ++ exe.toString)
  pure 1
