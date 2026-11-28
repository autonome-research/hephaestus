# Replacement sink handle with latch — dimensioned blueprint (SYNTHETIC FIXTURE)

This is a **synthetic, fully dimensioned test blueprint** for the Hephaestus
integration fixture suite. It describes no real product and no manufactured
article; every dimension below was authored for geometric regression testing.
Printable geometry does not certify load or material performance.

All dimensions are in **millimetres**. The datum scheme: the handle hub axis
is the world Z axis; the hub bottom face lies in the plane z = 0; the latch
pin axis is parallel to Z at x = `latch_offset_x`, y = 0; the latch socket is
a separate fixed part whose top face lies at z = -`socket_standoff`.

## Dimension table

| key                  | value_mm | meaning |
|----------------------|----------|---------|
| spindle_section      | 8.0      | spindle cross-section, square (side) |
| spindle_length       | 24.0     | spindle bar length |
| spindle_protrude     | 5.0      | spindle length below the hub bottom face |
| hub_bore             | 8.2      | hub square bore side (clearance fit over the spindle) |
| hub_size             | 28.0     | hub square boss side |
| hub_height           | 18.0     | hub boss height |
| lever_length         | 90.0     | lever bar length along +x starting at the bore wall (x = hub_bore/2), so it never refills the bore; embed into hub material is 28/2 - 8.2/2 = 9.9 and the tip sits at x = 4.1 + 90 = 94.1 |
| lever_width          | 12.0     | lever cross-section width (y) |
| lever_height         | 12.0     | lever cross-section height (z) |
| latch_offset_x       | 9.0      | latch pin axis offset from the hub axis |
| latch_pin_diameter   | 6.0      | latch pin diameter |
| latch_pin_reach      | 19.0     | exposed pin length below the hub bottom face |
| latch_pin_embed      | 2.0      | pin embed into the hub |
| socket_standoff      | 10.0     | hub bottom face to socket top face |
| socket_block         | 20.0     | socket block side (square in plan) |
| socket_height        | 12.0     | socket block height |
| latch_socket_diameter | 6.3     | socket bore diameter (clearance over the pin) |
| latch_socket_depth   | 9.5      | socket bore depth from the socket top face |

## Derived fit facts (restated so a reader can check the arithmetic)

- spindle/hub radial clearance per side: (8.2 - 8.0) / 2 = 0.10 mm
- pin/socket radial clearance per side: (6.3 - 6.0) / 2 = 0.15 mm
- pin engagement: pin tip at z = -19.0; socket floor at
  z = -(10.0 + 9.5) = -19.5; tip clearance 0.5 mm
- spindle lower end at z = -5.0 clears the socket top (z = -10.0) by 5.0 mm
