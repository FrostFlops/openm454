; Formal proof for ALGO-RECOVER-01 / REQ-RECOV-001
; Models the 4-tier recovery FSM:
;   tier 0 = no recovery ops (healthy open)
;   tier 1 = L1 ForceAcquire (CTRL=0/ACTION=4)
;   tier 2 = L2 clearHalt(0x86)
;   tier 3 = L3 FPGA PROG_B reload
;   tier 4 = L4 opt-in resetDevice
; Proves:
;   1) Healthy open executes 0 recovery ops (tier_next == 0)
;   2) Default recover without opt-in usb_reset never triggers tier 4 (tier_next <= 3)
;   3) Any EP0-alive fault maps to a bounded tier in 1..4
(set-logic QF_LIA)

(declare-const healthy Bool)
(declare-const ep0_alive Int)
(declare-const usb_reset Bool)
(declare-const reload_fpga Bool)
(declare-const ep86_halt Bool)
(declare-const tier_next Int)
(declare-const recover_ops Int)

(assert (or (= ep0_alive 0) (= ep0_alive 1)))
(assert (= recover_ops (ite healthy 0 tier_next)))
(assert (= tier_next
           (ite healthy 0
             (ite usb_reset 4
               (ite reload_fpga 3
                 (ite ep86_halt 2 1))))))

; Negation of:
;   (healthy => recover_ops == 0) /\
;   ((not healthy and ep0_alive == 1) => (1 <= tier_next <= 4)) /\
;   ((not healthy and not usb_reset) => tier_next <= 3)
(assert (not (and
  (=> healthy (= recover_ops 0))
  (=> (and (not healthy) (= ep0_alive 1)) (and (>= tier_next 1) (<= tier_next 4)))
  (=> (and (not healthy) (not usb_reset)) (<= tier_next 3)))))

(check-sat)
