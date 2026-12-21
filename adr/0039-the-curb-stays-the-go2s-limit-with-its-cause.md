# 0039: The 10 cm curb stays the Go2's stated limit, with its cause: a hind shin caught on the curb's edge

Status: Accepted · Date: 2026-12-21 · Milestone: A2

## Context
Since ADR-0037 the one thing that ends a walking shift is the 10 cm curb in front of the yard's door: over 524 walks to the door the Go2 stops on it 6 times and tips over past it twice. The cause was not known. It was looked for with a time limit, on a prototype that walks the climb alone: from `kerb_front` up to `door_C` and back down, thousands of times, with the pose, the feet and their contacts recorded at every control period (MuJoCo 4.1.0, macOS arm64). As the code is, 7,200 climbs give 42 falls and 128 stops: one fall in 170 and one stop in 56, where the shifts have one in 260 and one in 90.

**Both begin with a hind shin on the curb's edge.** The front feet step up. A hind foot comes down on the lower ground right before the riser, its center 3 to 4 cm from it, the body walks on, and that leg ends stretched out behind with its shin lying on the upper edge of the curb: a contact of the calf with the edge of the box, its normal horizontal, 3 to 18 N in the two stops looked at. One climb in ten spends 2.8 s or more over the 35 cm in which the hind feet get up, where the median spends 0.7 s.

- **A stop.** The walking policy stands still on two diagonal feet, the front foot of the other diagonal held 26 cm up and the caught foot hardly loaded. Nothing changes from one control period to the next and the pose holds until the walk ends `stuck`, 4 s later. `navigate` walks again from the same pose and stops again three times in four (96 of 128).
- **A fall.** The caught leg comes free, the front feet stop stepping, the hind end rises and the robot goes over its front feet: past 60 degrees 0.6 to 0.75 m beyond the edge, where the two falls of ADR-0037 are. The 16 falls looked at are this one.

Where the hind foot lands decides it, and the policy walks blind: the speed of the climb moves the rates without order. At 0.4 m/s the Go2 stops on one climb in four (616 of 2,400). At 0.8 m/s it stops on one in ten and falls on one in 35 (82 and 23 of 800). At 1.0 m/s it stops on one in 25 (32 of 800). The plans climb at 0.6 m/s.

Options, measured on the same prototype over 2,400 climbs each unless said, where the code as it is gives 16 falls and 38 stops:

1. **The sensor noise the policy was trained with** (uniform, HIMLoco's `noise_scales`), in case the simulator's exact readings are what holds the still pose. 17 falls and 53 stops.
2. **A gentler arrival**: `door_C` half a meter farther from the edge, the slow-down kept for the last 20 cm, or no sidestep over the last half meter. 7, 5 and 12 falls, and 29, 41 and 53 stops. The braking after the edge seems to have a part in the falls and has none in the stops. The door stands 0.9 m from the edge so that its sign is in the camera's view.
3. **A step back.** A walk that asks for forward speed and makes no progress for 1.5 s asks for 0.8 s of walking backward, then goes on, twice at most. The command passes through zero, the maneuvering policy takes the robot and stands it level about 3 cm back, and the walking policy starts again from there. On 4,800 other climbs: 4 falls and 5 stops, where the code as it is gives 26 and 90, and all 5 arrive on the second walk. After 1 s without progress instead of 1.5 s: 1 fall and 6 stops. After 0.6 s: 7 and 5. Stepping back for 1.2 s: 2 and 22. Standing for 0.8 s without stepping back: 3 and 60.
4. **Holding the speed while the nose is down** (a pitch over 0.2 rad), so that the walk does not ask the robot to brake as it goes over. On the 4,800 climbs: alone, 11 falls and 74 stops; with the step back, 1 and 5.

Then the step back in walking shifts, where a climb comes at the end of a patrol:

| Shifts | As the code is (ADR-0037) | Step back after 1 s | Step back after 1.5 s, speed held |
|---|---|---|---|
| `yard_shift`, 8 hours, seeds 0 to 9 | 9 complete, 1 fall | 8 complete, 2 falls | 6 complete, 4 falls |
| `yard_alarms`, 7 hours, seeds 0 to 29 | 29 complete, 1 fall | not run | 30 complete |

No mission of these 50 shifts fails on a stop, and the step back is taken 137 times, every time at the curb. The falls stay: 6 in 561 patrols of the yard, where the code as it is has 1 in 296. The numbers are too small to say that it is worse, and enough to say that it is not the prototype's eight times better. In the two falls looked at in these shifts the hind foot is at the riser for 0.3 and 0.5 s, the walk does not stall and no step back is asked. In the one with the speed held the robot goes over all the same.

## Decision
- **Nothing changes in the walk.** The 10 cm curb stays the Go2's stated limit, `max_step_m` 0.10 m, with the rates of ADR-0037 and now with its cause.
- **The step back is not built.** It removes the stops, which cost a mission and no shift. In shifts it does not remove the falls, which end one.
- **The documents say the cause** where they gave the rates: the runtime's README and milestone A2 of the spec.

## Consequences
- **On a curb of 10 cm the Go2 will now and then stop or fall, at any speed.** `spingi check` warns of a leg over an edge higher than the profile's figure (ADR-0036), and this curb is at the figure, not over it. The figure stays where it is because about 98 climbs in 100 arrive.
- **The fall is the walking policy's own**, after a hind leg is held for as little as 0.3 s. Nothing the walk asks of the policy was found to prevent it: not a speed, not the braking, not a step back. What is left to try is outside the walk: another policy for edges, or feet placed by sight, which a blind policy does not have.
- **The step back is measured, and can be built if stops come to matter**, after a larger sample of shifts: in the 30 shifts with alarms it is taken 36 times, all 600 alarms are looked at, and the median shift looks at its alarms in 113 s, as before.
- **Why the prototype and the shifts differ is not known.** The prototype comes back down from the door and turns around in front of the curb, and starts its climb turned about 4 degrees to one side. In the two patrols looked at the Go2 arrives from the foot of the ramp and starts it turned about 5 degrees to the other. The angle was not measured as a cause.
- **Not measured**: curbs of other heights, the G1 (it falls at any step of 6 cm or more, ADR-0015), Linux, and MuJoCo older than 4.1.0.
- **Verified** by the measurements above, made on prototypes that are not in the repository. The code and its tests are unchanged.
