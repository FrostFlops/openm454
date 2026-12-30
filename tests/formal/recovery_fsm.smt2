; Formal proof for ALGO-RECOVER-01 / REQ-RECOV-001
; Models the safe 3-tier recovery FSM (L4 resetDevice is disabled):
;   tier 0 = no recovery ops (healthy open)
;   tier 1 = L1 ForceAcquire (CTRL=0/ACTION=4)
;   tier 2 = L2 clearHalt(0x86)
;   tier 3 = L3 FPGA PROG_B reload (after L2 clearHalt)
; Proves:
;   1) Healthy open executes 0 recovery ops (tier_next == 0)
;   2) Any EP0-alive fault maps to a bounded tier in 1..3 (never reaches resetDevice)
(set-logic QF_LIA)

(declare-const healthy Bool)
(declare-const ep0_alive Int)
(declare-const reload_fpga Bool)
(declare-const ep86_halt Bool)
(declare-const tier_next Int)
(declare-const recover_ops Int)

(assert (or (= ep0_alive 0) (= ep0_alive 1)))
(assert (= recover_ops (ite healthy 0 tier_next)))
(assert (= tier_next
           (ite healthy 0
             (ite reload_fpga 3
               (ite ep86_halt 2 1)))))

(assert (not (and
  (=> healthy (= recover_ops 0))
  (=> (and (not healthy) (= ep0_alive 1)) (and (>= tier_next 1) (<= tier_next 3))))))

(check-sat)
