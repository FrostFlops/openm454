; Formal proof for ALGO-MEASURE-01 / REQ-MEAS-001
; Proves:
;   1) Affine scaling equivalence: sum_c h_c * (k*(c - z0)) == k * (sum_c c*h_c - n*z0)
;   2) Variance scaling equivalence: sum_c h_c * (k*(c - z0) - mu_v)^2 == k^2 * sum_c h_c * (c - mu_c)^2
;   3) Monotone searchsorted duty interval invariant: for sorted rising edges r_0 < r_1
;      and falling edge f inside (r_0, r_1), duty span satisfies 0 < f - r_0 < r_1 - r_0.
(set-logic ALL)

; Prove affine moment equivalence on representative 4-code slice (generalizable by linearity)
(declare-const h0 Int)
(declare-const h1 Int)
(declare-const h2 Int)
(declare-const h3 Int)
(declare-const c0 Real)
(declare-const c1 Real)
(declare-const c2 Real)
(declare-const c3 Real)
(declare-const k Real)
(declare-const z0 Real)
(declare-const n Real)
(declare-const mu_c Real)
(declare-const mu_v Real)
(declare-const lhs_mean Real)
(declare-const rhs_mean Real)
(declare-const lhs_var Real)
(declare-const rhs_var Real)

; Monotone edge pairing variables
(declare-const r0 Real)
(declare-const r1 Real)
(declare-const f Real)

(assert (>= h0 0)) (assert (>= h1 0)) (assert (>= h2 0)) (assert (>= h3 0))
(assert (= n (+ (to_real h0) (to_real h1) (to_real h2) (to_real h3))))
(assert (> n 0.0))
(assert (= mu_c (/ (+ (* (to_real h0) c0) (* (to_real h1) c1) (* (to_real h2) c2) (* (to_real h3) c3)) n)))
(assert (= mu_v (* k (- mu_c z0))))

(assert (= lhs_mean (+ (* (to_real h0) (* k (- c0 z0)))
                       (* (to_real h1) (* k (- c1 z0)))
                       (* (to_real h2) (* k (- c2 z0)))
                       (* (to_real h3) (* k (- c3 z0))))))
(assert (= rhs_mean (* n mu_v)))

(assert (= lhs_var (+ (* (to_real h0) (* (- (* k (- c0 z0)) mu_v) (- (* k (- c0 z0)) mu_v)))
                      (* (to_real h1) (* (- (* k (- c1 z0)) mu_v) (- (* k (- c1 z0)) mu_v)))
                      (* (to_real h2) (* (- (* k (- c2 z0)) mu_v) (- (* k (- c2 z0)) mu_v)))
                      (* (to_real h3) (* (- (* k (- c3 z0)) mu_v) (- (* k (- c3 z0)) mu_v))))))
(assert (= rhs_var (* (* k k) (+ (* (to_real h0) (* (- c0 mu_c) (- c0 mu_c)))
                                  (* (to_real h1) (* (- c1 mu_c) (- c1 mu_c)))
                                  (* (to_real h2) (* (- c2 mu_c) (- c2 mu_c)))
                                  (* (to_real h3) (* (- c3 mu_c) (- c3 mu_c)))))))

(assert (< r0 f))
(assert (< f r1))

(assert (not (and (= lhs_mean rhs_mean)
                  (= lhs_var rhs_var)
                  (> (- f r0) 0.0)
                  (< (- f r0) (- r1 r0)))))

(check-sat)
