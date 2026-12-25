# 0041: In real time the simulator keeps the wall clock's pace

Status: Accepted · Date: 2026-12-25 · Milestone: A2 · Amends [0040](0040-a-shift-takes-events-from-a-program.md)

## Context
Since ADR-0040 a shift that listens runs at the pace of the wall clock. In simulation it did not keep it: the simulator slept the whole length of a step after computing it, so every step took its length and its computing. ADR-0040 measured it and left it: in five minutes of `yard_alarms` the robot's clock fell behind by 14 % gliding and 20 % walking while the robot moved.

The times of a shift are the robot's. A time to a look read 92 s where a wall clock read 104 s, and an alarm sent 40 s after the launch was dated 33 s. The same sleep paces `spingi run --realtime` and `--view`: the robot on the screen moved that much slower than its speed.

## Decision
In real time the simulator sleeps until the wall clock reaches the simulated one: what the computing left of the step, for a tick of a walk and for a step of a wait alike.

- **Behind by up to half a second, it recovers**: the next steps are not slept until the two clocks meet. A camera frame drawn and read at a waypoint, a quarter of a second, is recovered this way.
- **Further behind, it gives the time up.** The robot does not sprint after a person's answer or a debugger: the two clocks start together again from there.
- **The two clocks start together at the robot's first step.** What comes before it is not counted.
- **Nothing else changes.** The steps computed are the same ones: only the sleeps differ. A simulation as fast as possible, the default, does not sleep and is not touched.

## Consequences
- **A live shift's clock is the wall clock's, within half a percent.** The two shifts of ADR-0040 again, same laptop (macOS, arm64), the pump's alarm typed 40 s after the launch:

  | | Gliding, before | now | Walking, before | now |
  |---|---|---|---|---|
  | Wall clock for the 300 s of the shift | 323 s | 300.5 s | 335 s | 300.6 s |
  | Behind while the robot moves | 14 % | 0.5 % | 20 % | 0.3 % |
  | The alarm's time on the robot's clock | 33 s | 39 s | 34 s | 39 s |

  What is left is half a second, once: the first camera frame of the shift, drawn before the robot's first step. After a frame at a waypoint the robot's clock is a quarter of a second behind, and it recovers within the next steps.
- **Half a second, not a tenth.** With a tenth of a second the robot's clock still fell behind by 3.4 % gliding and 2.4 % walking: the frame at every waypoint, a dozen in a patrol, was given up each time.
- **An alarm's time to a look depends on the step it falls in, and now it shows.** Gliding, the robot looks at the pump 86 s after the alarm (92 s before). Walking, 140 s (95 s before): on a clock that is no longer behind, the same alarm arrives 3 s after a step ended instead of 2 s before, and waits for the 50 s of the next one. An alarm is taken in between two steps (ADR-0035); how long that takes is the length of the step.
- **A machine that computes a step slower than its length cannot keep the pace.** It runs without sleeping, the time is given up half a second at a time, and the robot's clock falls behind as before. Not seen on this laptop, where a step of 20 ms takes about 3 to 4 ms.
- **Fast runs give the figures they gave.** No golden episode and no timeline's shift runs in real time. `spingi run --realtime` on `demo_inspection_round` ends as it did, 9 steps of 9, its 39.4 s of robot time in 40.7 s with the launch.
- Two tests in `tests/sim/test_robot_time.py`, on a wall clock of their own: a walk and a wait take on it what they take on the robot's whatever a step costs, a short pause is recovered and a long one is given up.
