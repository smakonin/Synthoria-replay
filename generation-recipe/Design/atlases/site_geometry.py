"""Shared atlas/map geometry in metres. Commercial coordinates follow parcel edges."""
MILL_BUILDINGS = [
    (154,64,48,33,'01','Saw hall'), (157,109,48,40,'02','Planer hall'),
    (48,104,55,36,'03','Kiln bank'), (48,152,84,28,'04','Dry lumber shed'),
    (9,95,31,30,'05','Maintenance'), (151,164,32,24,'06','Boiler / services'),
    (220,149,35,22,'07','Mill office'), (83,80,45,17,'08','Packing'),
]
def service_road(start, south_boundary_y):
    return [start,(219,122),(213,140),(213,208),(45,208),(10,210),(-45,226),
            (-124,255),(-195,309),(-241,348),(-241,south_boundary_y)]

CANOPY = (14,15,20,24)
ISLANDS = [(18,21,2,12),(28,21,2,12)]
STORE = (40,27,20,14)
CUSTOMER_WALK = (40,24,20,3)
DELIVERY = (44,42,14,7)
STORE_BAYS = [(40+j*3.3,17,3.3,5.5) for j in range(5)]
EV_PAVEMENT = (3,12,45,31)
EV_BAYS = [(16+3.6*j,27,3.6,6.2) for j in range(4)]
EV_WALK = (16,33.2,14.4,2.2)
PEDESTALS = [(x-.45,33.3,.9,.9) for x in (19.6,26.8)]
TRANSFER = (30.4,27,2.4,6.2)
