# Enclosure design | Rev C

Copyright 2026 Adrian Davis. SPDX-License-Identifier: CERN-OHL-P-2.0.
The [editable source](cad/AMP2150A_Enclosure_RevC.scad) is the preferred form for modifications.

A two-part vented snap-fit case for a 90 × 90 mm amplifier PCB. The RJ45 connector faces outwards through the removable lid and the speaker lead exits the seam through a side-loading notch. The PCB used for the prototype is marked AMP2105A_1V2; verify your board revision and measurements.

![CAD overview, Rev B before pin-size adjustment](images/enclosure-preview.jpg)

## Downloads

| File | Purpose |
| --- | --- |
| [RJ45 lid, Rev C](stl/RJ45_Lid_RevC.stl) | Removable panel with four snap fingers and 2.5 mm locating pins |
| [Speaker mounting shell, Rev B/C](stl/Speaker_Mount_Shell.stl) | Vented enclosure with flat back and cable tie anchors |
| [RJ45 fit gauge](stl/RJ45_Fit_Gauge.stl) | 30 × 30 mm opening test piece |
| [Clip test lid](stl/Clip_Test_Lid.stl) | Latch test |
| [Clip test shell](stl/Clip_Test_Shell.stl) | Matching release-window test |
| [OpenSCAD source](cad/AMP2150A_Enclosure_RevC.scad) | Parametric model for all printable parts |

## Dimensions

| Parameter | Value |
| --- | --- |
| Enclosure envelope | 118 × 112 × 38.7 mm |
| PCB | 90 × 90 mm, 4 mm corner hole inset, assumed 1.6 mm thickness |
| PCB mounting holes (measured) | 2.8 mm |
| Locating pins | 2.5 mm, 0.3 mm tip chamfer |
| RJ45 body (measured) | 16.2 × 16.8 mm; height about 12.8–12.9 mm |
| RJ45 opening | 17.1 × 17.7 mm |
| Max measured component height | 17.6 mm; 3.5 mm nominal free space |
| Wall / face / floor | 2.4 / 2.6 / 3.0 mm |
| Cable corridor | 18.4 mm wide |
| Cable seam notch | 7.4 mm for nominal 6.2 mm cable OD; verify cable |
| Cable-tie anchor tunnel | 4.6 mm, suitable starting point for 2.5–3.6 mm wide ties |

## Printing

Print the gauge and matching clip samples first. Recommended starting point: PETG, 0.4 mm nozzle, 0.20 mm layers, 4 walls, 5 top/bottom layers and 20–30% infill. Disable fuzzy skin. Print each main part with its broad outside face against the bed, as exported. Inspect the slicer preview for vent bridges and use local supports only if needed; keep latch windows clear.

![Print orientation guide (Rev B geometry; same orientation for Rev C)](images/print-orientation.jpg)

Deburr openings gently. Check the PCB drops onto all four pins without forcing; the support shoulders must only contact the mounting-hole annuli. Only the RJ45 lid needs replacing if you already printed Rev B.

## Assembly

1. Disconnect PoE and speaker connections before assembly or servicing.
2. Place the PCB on the lid's locating pins, with the RJ45 jack facing through the opening. Verify no components or solder joints touch the supports.
3. Verify the board manufacturer's output pinout, impedance and power ratings before connecting the speaker lead. Route the insulated cable along the wide side gutter, around the guide posts, and secure it to the integrated tie saddles without crushing the jacket.
4. Feed the cable sideways into the seam notch with sufficient bend radius and slack at the PCB connector.
5. Align the shell and press along the edges until the four snap clips engage. Check the cable isn't pinched.
6. To open, de-energise and use a small flat screwdriver through the side release windows, pushing clips gently inward while separating the seam.

![Prototype side view, ventilation and cable exit](images/prototype-side.jpg)

## Safety and limitations

This is an indoor vented prototype, not IP, flame, plenum or commercial safety certified. Check component clearance, insulation, wiring and temperature at maximum expected continuous load and ambient temperature. Keep vents clear. PETG is not inherently flame retardant. The cable ties are not certified strain relief; verify that speaker cable pulling does not load the PCB connector and use suitable protection against chafing. Do not rely on adhesive alone for suspended or overhead installations. Use suitably rated mechanical secondary retention and check applicable speaker, fire containment and installation requirements.

The prototype has been printed and photographed. Rev C's locating-pin fit has not been independently physically validated, nor have thermal performance, clip endurance or mechanical loads. Verify all dimensions with your board and printer before production.

## Modify

Open the SCAD file in OpenSCAD. Select `part` from `lid`, `shell`, `port_gauge`, `clip_test_lid`, or `clip_test_shell`, render (F6), then export STL. `assembly` and `exploded` are inspection views only. Change the named dimensions instead of scaling the finished STLs. See the [change log](CHANGELOG.md).
