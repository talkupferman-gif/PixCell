# Two-stage research decisions

**Who this is for:** readers who need the *why* behind the cascade design.

Researched 12 November 2026. This document is the basis for `astroseg.cascade`
in this monorepo (`astroseg/src/astroseg/cascade/`). The implementation is a
trainable research baseline, not a pretrained or biologically validated model.

How to run it locally: [two-stage-local-annotation-app.md](two-stage-local-annotation-app.md).
Checks: [two-stage-validation-record.md](two-stage-validation-record.md).

## Agreed behavior

- One detector class: cells of the population revealed by the target stain, irrespective of subtype.
- Each detector proposal contains a full-cell rectangle and a target point. Neighboring cells may occur inside the rectangle; the second model must select the prompted cell.
- Preserve native XY resolution. Pad small crops with constant background. Subdivide oversized regions into overlapping, fixed-size crops with the same parent identity.
- Read the same reference coordinates from the previous, center and next focal planes. Emit a separate target mask on every available plane.
- Reconcile successive triplets across the stack. Preserve ambiguous links for review.
- Image alignment, XY spacing and z spacing are currently unknown. Require explicit order confirmation and alignment review for triplets; permit unknown physical spacing. Do not present focal masks as verified physical 3D or fabricate physical measurements.
- Two independent annotation/training modes in the browser application. Keep the existing annotation workspace and existing model checkpoints available.

## Tools and architecture comparison

| Component | Research finding | Decision for this implementation |
|---|---|---|
| SVS input | OpenSlide supports bounded reads from slide pyramids; locations use level-0 coordinates. | Reuse AstroSeg's bounded OpenSlide reader; lazy regions, limited open handles, explicit native coordinates. Pyramid levels never represent z. |
| Tiled detection | SAHI supplies sliced inference around existing detectors. | Apply overlapping tiles with context margins and a nonoverlapping responsibility core. Avoid creating an in-memory full-slide image. |
| Cell detection followed by segmentation | CellSAM uses CellFinder to create box prompts for SAM. Its detector uses Anchor DETR; the paper discusses the recall problem of suppressing overlapping cellular boxes. | Adopt the separate detection/prompted-segmentation design. Do not assume CellSAM's reported performance transfers to branched brain cells. |
| Detector options | DETR/DINO use set prediction; CenterNet uses point-based localization with geometric outputs. | Implement a compact, trainable point-and-extent detector as the initial controlled baseline. Target points need not coincide with geometric box centers. Preserve overlapping boxes; suppress only heatmap peaks locally. Expose width and native inference scale. |
| 3D segmentation | nnU-Net supplies strong task-adaptive 2D/3D baselines; MONAI provides medical-volume architectures and prompted inference tools. | Implement a target-conditioned residual U-Net with shared plane encoding, full-resolution skip features, depth attention and anisotropic depth convolutions. No pooling in z. Three planes by default; the model/data CLI supports larger odd windows. |
| SAM family | SAM 2/MedSAM2 support propagation through ordered images; SAM 3 supplies image/video segmentation and fine-tuning code. | Useful future comparison and annotation-assistance backends. Their pretrained performance on this stain, thin branches and focal ambiguity is unverified. No SAM weights are silently downloaded or represented as trained AstroSeg weights. |
| Thin branches | clDice adds skeleton-based agreement to segmentation losses. | Use masked BCE, Dice and optional in-plane soft-clDice. In-plane topology avoids assuming isotropic voxel spacing in a sparse focal stack. A soma head is supervised only where soma labels are available. |

The detector's full-resolution frontend feeds a multiscale feature map at stride four. It predicts a one-class heatmap, subpixel target offsets, and four distances from the target to box edges. Colliding training target points on the output grid produce an explicit error; reduce inference scale or revise the annotations rather than silently dropping a cell.

The second model receives RGB, a target-point heatmap, relative XY target coordinates, observed-pixel validity and z-known information. Signed relative target coordinates still distinguish the target when its soma lies outside an oversized region's extension crop. This is a useful conditioning mechanism, not proof that distant branch ownership is solved. Such crops require validation with competing cells.

The current networks train from scratch or fine-tune their own compatible checkpoints. They do not implement pretrained DINO, CellFinder, nnU-Net, MONAI or SAM internally. Those systems remain candidates for measured comparisons once a representative pilot dataset exists. Choosing a large model by reputation would not establish thin-process accuracy.

## Data and annotation contract

Coordinates are native reference pixels, rectangles are half-open `[x0,y0,x1,y1]`, and exported array order is Z,Y,X (RGB images are Z,Y,X,C). `origin_xy` maps output pixel (0,0) back to the slide, including constant padding. Each crop records its source rectangle and missing-plane validity.

Stack manifests explicitly list plane IDs and paths in reviewed order. They record `pixel_size_um` and each `z_um` as numbers or `null`, plus `alignment_reviewed` and `depth_mode`. CLI readers support reviewed translations using `source = reference + translation`. The browser expects externally aligned images and exports identity translations.

Datasets list stack manifests, frozen annotation exports, real donor IDs and train/validation/test assignments. Box labels and target-mask labels are separate. Cell masks retain independent persistent IDs and can overlap. A detector-complete rectangle does not establish mask-complete background.

The five quality grades retain the agreed policy: 5 = full mask supervision, 4 = lower mask weight, 3 = presence without outline supervision, 2 = ignored, 1 = rejected proposal. Ungraded labels are ignored. Rejected segmentation proposals supervise target presence rather than erasing another cell's pixels. Unknown mask territory and uncertain areas are excluded from shape loss.

Plane-level completeness is a review state, not a second quality grade. It is tied to the immutable mask version; editing a mask invalidates its earlier completeness review. Whole-cell grades remain shared across planes.

## Reconstruction and limitations

Inference saves each work unit and fingerprints source metadata/file state, checkpoints and configuration. Resume with changed inputs is rejected. Native TIFF triplets, coordinate JSON, sparse probability fragments, link tables and identity tables are retained. Overlapping fragments are fused into per-cell, per-plane sparse chunks; cells can overlap each other.

Cross-triplet association currently compares valid shared-plane mask overlap and target proximity, then uses mutual-best separation and a same-plane identity guard. This is a conservative geometric baseline, not a learned association network. Without a validation-selected link threshold, links remain unresolved proposals. This is deliberate: there is no calibrated threshold available yet. The app's default prediction jobs therefore require review of cross-triplet associations.

Every output retains source-boundary and missing-neighbor flags. Supported probabilities are fused; linking never inserts foreground voxels between separated branches. The pipeline does not yet solve axial deblurring, automatically extend beyond every undersized detector box, or derive trustworthy physical morphology from unknown spacing. The fixed-size crops preserve source pixels, but cannot recover a branch the detector and its configured margin never included.

## Required pilot before an accuracy claim

1. Obtain representative aligned focal stacks and verify their biological depth information.
2. Annotate overlapping cells, thin processes, stain variation, absent somas, process-only extensions, missing planes and acquisition boundaries.
3. Split by donor before cropping. Freeze validation criteria before comparing models; leave test donors untouched.
4. Measure detector target recall and retained branch coverage, not merely box IoU. Compare perfect human prompts with predicted prompts to separate the two stages' errors.
5. Measure per-cell masks, centerline recall by thickness, branch ownership, broken branches, false joins, merges and splits. Evaluate every crop, including cells whose detection failed.
6. Calibrate linking and deferral on validation donors. Benchmark full-slide GPU memory, throughput, storage use and restart behavior on the intended cluster.

The shipped evaluation command reports crop-level mask/centerline metrics or detector target precision/recall. Full morphology, thickness-stratified ownership and expert agreement remain pilot evaluation work; these are not claimed by synthetic software tests.

## Primary sources

- [OpenSlide Python API](https://openslide.org/api/python/): region reading, pyramid levels and installation.
- [SAHI official repository](https://github.com/obss/sahi): sliced detection framework.
- [CellSAM paper, Nature Methods](https://www.nature.com/articles/s41592-025-02879-w): cell detection and box-prompt segmentation.
- [CenterNet official implementation](https://github.com/xingyizhou/CenterNet): point-based detection.
- [DETR official implementation](https://github.com/facebookresearch/detr) and [DINO official implementation](https://github.com/IDEA-Research/DINO): set-based detection candidates.
- [nnU-Net official repository](https://github.com/MIC-DKFZ/nnUNet): biomedical segmentation baselines.
- [MONAI VISTA3D](https://github.com/Project-MONAI/VISTA/tree/main/vista3d): prompted volumetric segmentation.
- [MedSAM2 official repository](https://github.com/bowang-lab/MedSAM2) and [SAM 3 official repository](https://github.com/facebookresearch/sam3): propagation and foundation-model comparisons.
- [clDice paper](https://arxiv.org/abs/2003.07311): topology-aware segmentation objective.
