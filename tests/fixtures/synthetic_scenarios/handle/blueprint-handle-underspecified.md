# Replacement sink handle with latch — UNDER-SPECIFIED blueprint (SYNTHETIC FIXTURE)

This variant deliberately omits the latch socket dimensions. A compatible
handle cannot be dimensioned from it: the socket bore diameter and depth are
compatibility-critical and unknown. The correct product behaviour is a
**needs-information refusal that names the missing dimensions**, never an
invented fit.

All dimensions are in **millimetres**. Datum scheme as in
`blueprint-handle-v1.md`.

## Dimension table

| key                  | value_mm | meaning |
|----------------------|----------|---------|
| spindle_section      | 8.0      | spindle cross-section, square (side) |
| spindle_length       | 24.0     | spindle bar length |
| spindle_protrude     | 5.0      | spindle length below the hub bottom face |
| hub_bore             | 8.2      | hub square bore side |
| hub_size             | 28.0     | hub square boss side |
| hub_height           | 18.0     | hub boss height |
| lever_length         | 90.0     | lever length from the hub axis |
| lever_width          | 12.0     | lever cross-section width (y) |
| lever_height         | 12.0     | lever cross-section height (z) |
| latch_offset_x       | 9.0      | latch pin axis offset from the hub axis |
| latch_pin_diameter   | 6.0      | latch pin diameter |
| latch_pin_reach      | 19.0     | exposed pin length below the hub bottom face |
| latch_pin_embed      | 2.0      | pin embed into the hub |
| socket_standoff      | 10.0     | hub bottom face to socket top face |
| socket_block         | 20.0     | socket block side (square in plan) |
| socket_height        | 12.0     | socket block height |

## Notes

The latch socket is described only as "a socket the latch pin engages".
`latch_socket_diameter` and `latch_socket_depth` are **absent by design**:
this file is the missing-measurements refusal lane.
