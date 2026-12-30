; Formal proof for ALGO-ALIGN-01 / REQ-ALIGN-001 (EP 0x86 wMaxPacketSize alignment)
; Proves that for every p > 0 and m = 1024, a = ((p + m - 1) div m) * m satisfies:
;   1) a >= p
;   2) a < p + m
;   3) a mod m == 0
;   4) (p mod m == 0) => a == p
; Negation must be unsat.
(set-logic QF_NIA)
(declare-const p Int)
(declare-const m Int)
(declare-const a Int)

(assert (= m 1024))
(assert (> p 0))
(assert (= a (* (div (+ p (- m 1)) m) m)))

(assert (not (and (>= a p)
                  (< a (+ p m))
                  (= (mod a m) 0)
                  (=> (= (mod p m) 0) (= a p)))))

(check-sat)
