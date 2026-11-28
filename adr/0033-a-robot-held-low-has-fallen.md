# 0033: A robot held low for a second has fallen, even if it has not tipped over

Status: Accepted · Date: 2026-11-28 · Milestone: A2 · Amends [0015](0015-physics-locomotion-and-outdoor-ground.md)

## Context
ADR-0015 calls a fall when the base tilts more than 60 degrees or drops under the walking policy's fall height (12 cm for the Go2, 45 cm for the G1). Eight simulated hours of the yard patrol, walking (ADR-0032), showed a third way down. In the mission due at 6:45, a Go2 foot caught in the ground's height field while the robot turned on its dock, and the robot went down twisted on its legs: base at 17 to 22 cm instead of 29, tilted about 30 degrees. Neither limit fired. The walk ended as stuck, the transit to the dock failed, and the shift ended as `stranded`, as if a standing robot could not find its way. A robot that is down needs a person, and the run, the shift report and the gate must all call it a fall.

## Decision
A base that stays under the walking policy's **down height** for **1 s** (`SimAdapter.DOWN_S`) is a fall. The adapter e-stops itself and raises `RobotFell` as for the other two limits, with a reason that says why: `its base stayed under 0.22 m for 1 s`. The tilt and fall-height limits stay, and still act at once. The down height belongs to the policy, like the fall height (`down_height_m` in `policy.json`): 0.22 m for both Go2 policies, 0.55 m for the G1's. The second counts stepped ticks: a wait (ADR-0032) does not step the physics.

## Consequences
- **Calibrated on what walking does.** Over 62 Go2 episodes in the yard, the test track and the lab, 28 of them from the shift, the base never stayed under 0.22 m for longer than 0.32 s. The longest dips are at kerb and step edges, where the ground under the base is already the upper side. At 6:45 it stayed under for 2.98 s, until the walk gave up as stuck. The G1 walks on floors at 0.77 m or more, and in its falls it spends at most 0.28 s under 0.55 m before the tilt or the fall height calls the fall. All 56 physics runs of the sample plans behind these figures, on both robots, end as before, with the same steps and simulated time. Golden episodes are kinematic and do not check falls.
- **Not a lower tilt limit.** A walking Go2 stays tilted for seconds while on its feet: 40 degrees for 3 s, rearing onto the kerb before stepping up, then walking on.
- **The shift says what happened.** Walking, seed 0, the mission due at 6:45 records `robot.fell` at 169 s and ends as `estop`, and the shift ends at 6:47:49 as `ESTOP` after 26 of 28 patrols. The A2 criterion is still not met walking: the cause, a foot caught in the height field (ADR-0015), remains.
- **The G1's figure is a margin, not a measurement.** No recorded G1 goes down without tipping over: pushed, it either holds or tips over. The figure is to be checked once a G1 kneels.
- On a real robot the base height comes from the vendor's state estimate, and the same rule applies with that robot's figures (M4.1).
- **Verified** by two physics tests, 8 out of 8 seeds each: pressed down on its base, the Go2 stays level at 18 cm and is called fallen after 1.44 s; pressed for 0.6 s, it walks on. A unit test checks that every policy's down height lies between its fall height and its standing height.
