"""Brightfield, overlap-capable astrocyte segmentation."""

__version__ = "0.3.0"

from .features import brightfield_features, optical_density
from .labels import import_label_map
from .pipeline import fit_from_dirs, smoke_test
from .sampling import sample_patches, sample_wsi
from .stains import apply_colour_deconvolution, designate_stains, estimate_stain_matrix

__all__ = [
    "apply_colour_deconvolution",
    "brightfield_features",
    "designate_stains",
    "estimate_stain_matrix",
    "fit_from_dirs",
    "import_label_map",
    "optical_density",
    "sample_patches",
    "sample_wsi",
    "smoke_test",
]

