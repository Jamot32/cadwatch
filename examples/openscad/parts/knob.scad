// A control knob with finger grooves and a D-shaped hole for a 6 mm shaft. Units: mm.
$fn = 96;

diameter = 30;
height = 16;
grooves = 18;      // finger grooves around the rim
groove_d = 3;
shaft_d = 6.2;     // 6 mm D-shaft plus clearance
shaft_flat = 4.7;  // from the flat to the round side, plus clearance
shaft_depth = 12;

difference() {
    cylinder(h = height, d = diameter);

    // finger grooves, cut 1 mm past the top and bottom faces
    for (i = [0 : grooves - 1])
        rotate([0, 0, i * 360 / grooves])
            translate([diameter / 2, 0, -1])
                cylinder(h = height + 2, d = groove_d);

    // the D-shaped shaft hole, from below
    translate([0, 0, -1])
        intersection() {
            cylinder(h = shaft_depth + 1, d = shaft_d);
            translate([-shaft_d / 2, -shaft_d / 2, 0])
                cube([shaft_d, shaft_flat, shaft_depth + 1]);
        }

    // a pointer line on top, 1 mm deep
    translate([diameter / 2 - 8, -0.75, height - 1])
        cube([6, 1.5, 2]);
}
