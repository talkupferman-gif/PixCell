import sys, json
from readlif.reader import LifFile
import xml.etree.ElementTree as ET

p = sys.argv[1]
lf = LifFile(p)
print("n images", len(lf.image_list))
print("LifFile attrs:", [a for a in dir(lf) if not a.startswith("__")])
for i, d in enumerate(lf.image_list):
    print(i, {k: d[k] for k in d if k not in ("offsets",)})
    break
img = lf.get_image(0)
print("LifImage attrs:", [a for a in dir(img) if not a.startswith("__")])
print("dims", img.dims, "dims_n", img.dims_n, "scale_n", img.scale_n, "bit_depth", img.bit_depth,
      "channels", img.channels, "nz", img.nz, "nt", img.nt, "mosaic", getattr(img, "mosaic_position", None))
# XML for channel/dimension descriptions of image 0
root = lf.xml_root
els = root.findall(".//Element")
print("xml elements:", len(els))
for el in els[:40]:
    name = el.attrib.get("Name")
    ch = el.findall("./Data/Image/ImageDescription/Channels/ChannelDescription")
    dm = el.findall("./Data/Image/ImageDescription/Dimensions/DimensionDescription")
    if ch or dm:
        print("ELEMENT", name)
        for c in ch:
            print("  CH", c.attrib)
        for d in dm:
            print("  DIM", d.attrib)
        break
