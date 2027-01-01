// AMP2150A PoE 30W Amplifier | screwless enclosure | mm | Rev D prototype, narrow version
// Prototype PCB silkscreen: AMP2105A_1V2. Verify board dimensions before printing.
// Copyright 2026 Adrian Davis
// SPDX-License-Identifier: CERN-OHL-P-2.0
// Source: https://github.com/themusicnerd/AMP2150A-PoE-30W-Amplifier
// Board drops onto locating pins in the mounting shell; the RJ lid clamps it from the other side.
// Print lid and shell as exported; 'assembly' is inspection only.
part = "lid"; // [lid,shell,assembly,exploded,cavity_gauge]
$fn = 48;

// User measured RJ45, tallest component and PCB holes; confirm cable OD.
pcb_w=90; pcb_h=90; pcb_t=1.6;
hole_inset=4; hole_d=2.8; // measured PCB hole diameter
pin_clearance=0.3; // diametrical clearance
pin_d=min(hole_d-pin_clearance,3.5);
pin_chamfer=0.3; // 45-degree tip chamfer
rj_h=13; // PCB RJ-side surface to metal jack face
rj_w=16.2; rj_l=16.8; // jack body envelope, not plug
rj_dx=0; rj_dy=0; // from board centre, component-side viewing orientation
max_component_h=17.6; // PCB component-side surface to highest component
cable_od=6.2;
rj_clear=0.45; // clearance EACH side
pcb_axial_play=0.25;
clip_clear=0.35; // between clip and shell inner side
wall=2.4; face=2.6; floor_t=3.0;
side_gap=0.6; // board edge to side wall, each side
by=6; top_clear=14; // clips and speaker lead are at the two ends, not the sides
bx=wall+side_gap;
W=pcb_w+2*bx; // narrow direction
H=by+pcb_h+top_clear;
D=rj_h+pcb_t+max_component_h+3.5+floor_t;
R=3.8; seam=face+0.2;
back_bevel=2; // clears the rounded corners at the floor of the speaker recess
pins=[for (x=[bx+hole_inset,bx+pcb_w-hole_inset],y=[by+hole_inset,by+pcb_h-hole_inset]) [x,y]];
// Ethernet jack supports. Positions from the AMP2105A_1V2 board layout:
// two spare 3 mm holes beside the jack, and a clear patch between its solder pins.
jack_side=[[bx+31,by+45],[bx+59,by+45]];
jack_mid=[bx+45,by+46.25];
post_z=rj_h+pcb_t+pcb_axial_play; // where the board rests in the shell
rjx=bx+pcb_w/2+rj_dx; rjy=by+pcb_h/2+rj_dy;
clip_x=[12,W-12]; clip_w=11; clip_t=1.65; clip_tip=19.6;
hook_peak=16.8; hook_reach=1.3; // projection beyond tongue
exit_x=26; // speaker lead leaves through the top end
tie_x=[50,62]; tie_w=7; tie_y=H-wall-2.7-tie_w/2;
eps=0.04;

module rr(w,h,r){
  hull() for(x=[r,w-r],y=[r,h-r]) translate([x,y]) circle(r=r);
}
module rounded_prism(w,h,r,z,hgt) {
  translate([0,0,z]) linear_extrude(height=hgt) rr(w,h,r);
}
module bevelled_prism(w,h,r,z,hgt,c){ // 45-degree bevel around the top edge
  rounded_prism(w,h,r,z,hgt-c);
  hull(){
    rounded_prism(w,h,r,z+hgt-c-0.01,0.01);
    translate([c,c,0]) rounded_prism(w-2*c,h-2*c,r-c,z+hgt-0.01,0.01);
  }
}
module clip_left(y) {
  a=wall+clip_clear;
  // Straight cantilever, root thickening and sloped insertion tooth.
  translate([a,y-clip_w/2,face-eps]) cube([clip_t,clip_w,clip_tip-face+eps]);
  translate([a,y+clip_w/2,0]) rotate([90,0,0]) linear_extrude(height=clip_w)
    polygon([[0,hook_peak-1.3],[0,hook_peak+2.6],[-hook_reach,hook_peak+0.7],[-hook_reach,hook_peak-0.35],[-0.15,hook_peak-1.3]]);
  // 45-degree root reinforcement on interior side.
  translate([a+clip_t-eps,y+clip_w/2,0]) rotate([90,0,0]) linear_extrude(height=clip_w)
    polygon([[0,face-eps],[1.1,face-eps],[0,face+1.5]]);
}
module clip_bottom(x){mirror([1,-1,0]) clip_left(x);}
module clip_top(x){translate([0,H,0]) mirror([0,1,0]) clip_bottom(x);}
module clip_windows(){
  for(x=clip_x) for(y=[-eps,H-wall-eps])
    translate([x-clip_w/2-0.55,y,hook_peak-1.9]) cube([clip_w+1.1,wall+2*eps,5.3]);
}
module locators(){
  // Lid standoffs. The four corners are recessed to receive the shell's pin tips.
  for(p=pins) translate([p[0],p[1],face-eps]) difference(){
    cylinder(h=rj_h-face+eps,d=6.5);
    translate([0,0,rj_h-face-1.15+eps]) cylinder(h=1.15+eps,d=4.0);
  }
  // These stop the board bowing when the network plug is pulled out.
  for(p=jack_side) translate([p[0],p[1],face-eps]) cylinder(h=rj_h-face+eps,d=6.5);
}
module post(p,d,root){
  translate([p[0],p[1],post_z]) cylinder(h=D-post_z-floor_t+0.05,d=d);
  translate([p[0],p[1],D-floor_t-3]) cylinder(h=3.05,d1=d,d2=root);
}
module stop_posts(){
  for(p=pins){
    post(p,6.4,9);
    // pin passes through the board and 0.65 mm into the lid standoff
    translate([p[0],p[1],rj_h-0.65]){
      cylinder(h=pin_chamfer,d1=pin_d-2*pin_chamfer,d2=pin_d);
      translate([0,0,pin_chamfer]) cylinder(h=post_z-rj_h+0.65-pin_chamfer+0.05,d=pin_d);
    }
  }
}
module jack_supports(){
  for(p=jack_side) post(p,7,11);
  post(jack_mid,5,9);
  // Rib ties the three posts together, 5 mm clear of the board.
  for(p=jack_side) hull() for(q=[p,jack_mid])
    translate([q[0],q[1],post_z+5]) cylinder(h=D-post_z-5-floor_t+0.05,d=3);
}
module port_cut(z=-eps,h=face+2*eps){
  translate([rjx-(rj_w+2*rj_clear)/2,rjy-(rj_l+2*rj_clear)/2,z])
    cube([rj_w+2*rj_clear,rj_l+2*rj_clear,h]);
}
module lid(){
  difference(){
    union(){
      rounded_prism(W,H,R,0,face);
      locators();
      for(x=clip_x){clip_bottom(x);clip_top(x);}
      // Alignment rails locate the side walls.
      for(y=[18,49,80]) for(x=[wall+clip_clear,W-wall-clip_clear-1.5])
        translate([x,y,face-eps]) cube([1.5,13,2.8]);
    }
    port_cut();
    // shallow bevel at outer face, clears jack edges without burying the socket
    translate([rjx,rjy,-eps])
      linear_extrude(height=0.65,scale=[(rj_w+2*rj_clear)/(rj_w+2*rj_clear+1.2),(rj_l+2*rj_clear)/(rj_l+2*rj_clear+1.2)])
        square([rj_w+2*rj_clear+1.2,rj_l+2*rj_clear+1.2],center=true);
  }
}
module vents(){
  for(y=[17,32,47,62,77,92]) for(z=[21.5,27,32.5]) for(x=[-eps,W-wall-eps])
    translate([x,y,z]) rotate([90,0,90]) linear_extrude(height=wall+2*eps)
      hull() for(d=[-4,4]) translate([d,0]) circle(d=3.2);
  // End vents sit clear of the snap windows.
  for(x=[16,32,48,64,80]) for(z=[24,28.5,33]) for(y=[-eps,H-wall-eps])
    translate([x,y,z]) rotate([-90,0,0]) linear_extrude(height=wall+2*eps)
      hull() for(d=[-4,4]) translate([d,0]) circle(d=3.2);
}
module cable_exit(){
  // Seam-open U notch. Cable loaded sideways before clipping cover.
  d=cable_od+1.2;
  translate([exit_x-d/2,H-wall-eps,seam-eps]) cube([d,wall+2*eps,d/2+0.4]);
  translate([exit_x,H-wall-eps,seam+d/2+0.4]) rotate([-90,0,0]) cylinder(h=wall+2*eps,d=d);
}

module tie_anchors(){
  // Cable runs along X in the top gutter; ties pass through in Y.
  for(x=tie_x) translate([x,tie_y,D-floor_t]) mirror([0,0,1])
    difference(){
      translate([-5,-tie_w/2,-0.1]) cube([10,tie_w,6.9]);
      translate([0,tie_w/2+eps,0]) rotate([90,0,0]) linear_extrude(height=tie_w+2*eps)
        polygon([[-2.3,0.6],[2.3,0.6],[2.3,2.5],[0,4.8],[-2.3,2.5]]);
    }
}
module shell_assembled(){
  difference(){
    union(){
      difference(){
        bevelled_prism(W,H,R,seam,D-seam,back_bevel);
        translate([wall,wall,0]) rounded_prism(W-2*wall,H-2*wall,max(R-wall,0.8),seam-eps,D-floor_t-seam+eps);
      }
      stop_posts(); jack_supports(); tie_anchors();
    }
    clip_windows(); vents(); cable_exit();
  }
}
module shell_print(){translate([0,H,D]) rotate([180,0,0]) shell_assembled();}
module mock_board(){
  color([0.04,0.42,0.23]) translate([bx,by,rj_h]) cube([pcb_w,pcb_h,pcb_t]);
  color([0.7,0.73,0.75]) translate([rjx-rj_w/2,rjy-rj_l/2,0]) cube([rj_w,rj_l,rj_h]);
  color([0.95,0.72,0.15]) translate([bx+39,by+2,rj_h+pcb_t]) cube([18,18,max_component_h]);
}
module mock_lead(){ // rough 6.2 mm lead route: two ties, then down to the exit
  zt=D-floor_t-6.8-cable_od/2-0.05; ze=seam+(cable_od+1.2)/2+0.4;
  p=[[66,tie_y,zt],[46,tie_y,zt],[38,tie_y,zt-4],[30,tie_y,ze+4],[exit_x,tie_y+1,ze],[exit_x,H+10,ze]];
  for(i=[0:len(p)-2]) hull() for(q=[p[i],p[i+1]]) translate(q) sphere(d=cable_od,$fn=20);
}
if(part=="lid") lid();
else if(part=="shell") shell_print();
else if(part=="cavity_gauge") difference(){ // quick outline to try in the speaker
  translate([0,H,4]) rotate([180,0,0]) bevelled_prism(W,H,R,0,4,back_bevel);
  translate([wall,wall,-1]) rounded_prism(W-2*wall,H-2*wall,max(R-wall,0.8),0,6);
}
else if(part=="assembly"){color([0.24,0.26,0.29]) lid();color([0.36,0.39,0.43,0.45]) shell_assembled();mock_board();}
else if(part=="exploded"){color([0.21,0.24,0.27]) lid();translate([0,0,18]) mock_board();translate([0,0,50]) color([0.37,0.40,0.43]) shell_assembled();}
