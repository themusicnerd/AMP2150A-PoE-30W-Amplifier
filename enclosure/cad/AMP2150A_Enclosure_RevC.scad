// AMP2150A PoE 30W Amplifier | screwless enclosure | mm | Rev C prototype
// Prototype PCB silkscreen: AMP2105A_1V2. Verify board dimensions before printing.
// Copyright 2026 Adrian Davis
// SPDX-License-Identifier: CERN-OHL-P-2.0
// Source: https://github.com/themusicnerd/AMP2150A-PoE-30W-Amplifier
// Board held between locating posts on RJ lid and stops on mounting shell.
// Print lid and shell as exported; 'assembly' is inspection only.
part = "lid"; // [lid,shell,assembly,exploded,port_gauge,clip_test_lid,clip_test_shell]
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
bx=7.2; by=8; gutter=18.4; top_clear=14;
W=bx+pcb_w+gutter+wall;
H=by+pcb_h+top_clear;
D=rj_h+pcb_t+max_component_h+3.5+floor_t;
R=3.8; seam=face+0.2;
pins=[for (x=[bx+hole_inset,bx+pcb_w-hole_inset],y=[by+hole_inset,by+pcb_h-hole_inset]) [x,y]];
rjx=bx+pcb_w/2+rj_dx; rjy=by+pcb_h/2+rj_dy;
clip_y=[30,H-30]; clip_w=11; clip_t=1.65; clip_tip=19.6;
hook_peak=16.8; hook_reach=1.3; // projection beyond tongue
exit_x=W-wall-7.0;
eps=0.04;

module rr(w,h,r){
  hull() for(x=[r,w-r],y=[r,h-r]) translate([x,y]) circle(r=r);
}
module rounded_prism(w,h,r,z,hgt) {
  translate([0,0,z]) linear_extrude(height=hgt) rr(w,h,r);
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
module clip_right(y){translate([W,0,0]) mirror([1,0,0]) clip_left(y);}
module clip_windows(){
  for(y=clip_y) for(x=[-eps,W-wall-eps])
    translate([x,y-clip_w/2-0.55,hook_peak-1.9]) cube([wall+2*eps,clip_w+1.1,5.3]);
}
module locators(){
  for(p=pins) translate([p[0],p[1],face-eps]){
    cylinder(h=rj_h-face+eps,d=6.5);
    translate([0,0,rj_h-face]) cylinder(h=pcb_t+0.65-pin_chamfer,d=pin_d);
    translate([0,0,rj_h-face+pcb_t+0.65-pin_chamfer]) cylinder(h=pin_chamfer,d1=pin_d,d2=pin_d-2*pin_chamfer);
  }
}
module stop_posts(){
  z=rj_h+pcb_t+pcb_axial_play;
  // relieved tips only bear at mounting holes; wide roots connect to floor
  for(p=pins) translate([p[0],p[1],z]){
    difference(){
      union(){
        cylinder(h=D-z-floor_t+0.05,d=6.4);
        translate([0,0,D-z-floor_t-3]) cylinder(h=3.15,d1=6.4,d2=9);
      }
      translate([0,0,-eps]) cylinder(h=1.15,d=4.0);
    }
  }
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
      for(y=clip_y){clip_left(y);clip_right(y);}
      // Alignment rails locate end walls, leave cable notch and ventilation open.
      for(x=[18,52,81]){
        translate([x,wall+clip_clear,face-eps]) cube([13,1.5,2.8]);
        translate([x,H-wall-clip_clear-1.5,face-eps]) cube([13,1.5,2.8]);
      }
    }
    port_cut();
    // shallow bevel at outer face, clears jack edges without burying the socket
    translate([rjx,rjy,-eps])
      linear_extrude(height=0.65,scale=[(rj_w+2*rj_clear)/(rj_w+2*rj_clear+1.2),(rj_l+2*rj_clear)/(rj_l+2*rj_clear+1.2)])
        square([rj_w+2*rj_clear+1.2,rj_l+2*rj_clear+1.2],center=true);
  }
}
module vents(){
  // End-wall crossflow; 11 mm bridge spans with rounded ends.
  for(x=[17,32,47,62,77,92]) for(z=[21.5,27,32.5]) for(y=[-eps,H-wall-eps])
    translate([x,y,z]) rotate([-90,0,0]) linear_extrude(height=wall+2*eps)
      hull() for(dx=[-4,4]) translate([dx,0]) circle(d=3.2);
  // Side vents low on shell, clear of the snap windows
  for(y=[14,45,60,H-14]) for(z=[24,28.5,33]) for(x=[-eps,W-wall-eps])
    if(z+1.6<D-floor_t-0.5)
      translate([x,y,z]) rotate([0,90,0]) linear_extrude(height=wall+2*eps)
        hull() for(dy=[-4,4]) translate([0,dy]) circle(d=3.2);
}
module cable_exit(){
  // Seam-open U notch. Cable loaded sideways before clipping cover.
  d=cable_od+1.2;
  translate([exit_x-d/2,-eps,seam-eps]) cube([d,wall+2*eps,d/2+0.4]);
  translate([exit_x,-eps,seam+d/2+0.4]) rotate([-90,0,0]) cylinder(h=wall+2*eps,d=d);
}
module cable_guides(){
  // Three rounded posts create a clear channel along right edge.
  for(y=[27,70,91]) translate([bx+pcb_w+4.4,y,D-floor_t-18]){
    cylinder(h=18.05,d=5.5);
    translate([0,0,15]) cylinder(h=3.05,d1=5.5,d2=8);
  }
}

module tie_anchors(){
  // Two support-free, integral cable-tie saddles in speaker cable gutter.
  // Pass tie in X direction through tunnel, around cable lying along Y.
  // 4.6 mm wide tunnel accommodates nominal 2.5-3.6 mm cable ties.
  for(y=[44,82])
    translate([exit_x-4.5,y,D-floor_t]) mirror([0,0,1])
      difference(){
        translate([0,-5,-0.1]) cube([9,10,6.9]);
        translate([-eps,0,0]) rotate([0,90,0])
          linear_extrude(height=9+2*eps)
            polygon([[-0.6,-2.3],[-0.6,2.3],[-2.5,2.3],[-4.8,0],[-2.5,-2.3]]);
      }
}
module shell_assembled(){
  difference(){
    union(){
      difference(){
        rounded_prism(W,H,R,seam,D-seam);
        translate([wall,wall,0]) rounded_prism(W-2*wall,H-2*wall,max(R-wall,0.8),seam-eps,D-floor_t-seam+eps);
      }
      stop_posts(); cable_guides(); tie_anchors();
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
if(part=="lid") lid();
else if(part=="shell") shell_print();
else if(part=="port_gauge") difference(){
  translate([rjx-15,rjy-15,0]) cube([30,30,face]); port_cut();
}
else if(part=="clip_test_lid")
  translate([0,-clip_y[0]+9,0]) intersection(){
    lid(); translate([0,clip_y[0]-9,0]) cube([14,18,22]);
  }
else if(part=="clip_test_shell")
  translate([0,clip_y[0]+9,25]) rotate([180,0,0]) difference(){
    union(){
      translate([0,clip_y[0]-9,seam]) cube([wall,18,25-seam]);
      translate([0,clip_y[0]-9,22]) cube([14,18,3]);
    }
    clip_windows();
  }
else if(part=="assembly"){color([0.24,0.26,0.29]) lid();color([0.36,0.39,0.43,0.45]) shell_assembled();mock_board();}
else if(part=="exploded"){color([0.21,0.24,0.27]) lid();translate([0,0,18]) mock_board();translate([0,0,50]) color([0.37,0.40,0.43]) shell_assembled();}
