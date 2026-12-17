"""Pixel masks for the geometry depth pipeline: water, dry ground, objects, wheels.

Design: docs/water_depth_segmentation.md, "Segmentation: what it must find".
The masks only say WHAT a pixel is; where it is in 3D comes from MoGe-2
(geometry_depth.py). SAM 3 (facebook/sam3, gated; access granted 2026-11-03)
finds every instance of a text phrase and masks it directly. Grounding DINO +
SAM 2.1 was the backend until then; it was dropped 2026-11-04 (owner: SAM 3
only, to save compute) -- its pilot rows stay in frames.jsonl under their
own config id.

Classes are queried separately (one phrase at a time) so a "road" mask can
never be labelled "car". Overlaps resolve in a fixed order: objects, then
water, then ground. Objects win over water because a water mask drawn around a
half-submerged car tends to swallow the car, and the car's lower edge is the
contact we want. A road mask spans the flooded part of the road too, so dry
ground is whatever ground is left after objects and water are removed.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import numpy as np

SAM3_ID = "facebook/sam3"

#: One query per class, phrases separated by periods; SAM 3 gets them one by one.
QUERIES = {
    "water": "flood water. muddy water. water.",
    "ground": "road. street. sidewalk. pavement. grass. parking lot. ground.",
    "object": ("car. truck. bus. van. person. wall. building. curb. pole. fence. "
               "tree trunk. stairs. door. fire hydrant. mailbox. traffic cone. traffic barrel. "
               "concrete barrier. guardrail. bollard. trash can."),
    "wheel": "tire. wheel.",
}
#: Parts with a fixed real size (route R's rulers, 2026-12-02). Kept OUT of the water / ground /
#: object masks, so adding them changes nothing for routes A / B / V.
PART_QUERY = "license plate. stop sign."
SAM3_THRESHOLD = 0.40
MAX_BOXES = 12          # per class
#: Water fallback (2026-12-16): on the 400-shot test set 99 frames got no water at all -- SAM 3 called
#: brown / grey floodwater "road" (92 of them: no water phrase scored >= 0.40). When the water query
#: covers < WATER_MIN_FRAC of the frame (the routes' own no_water cut), these phrases are asked at a
#: lower threshold. Probed on those 99 frames (doc, "Water fallback"): water on ~70 of them, by eye
#: mostly the flooded road. "flooded street" sometimes masks the whole scene (sky and captions
#: included, 0.8-1.0 of the frame): an instance over WATER_FALLBACK_MAX_FRAC is dropped.
WATER_MIN_FRAC = 0.01
WATER_FALLBACK = "floodwater. flooded road. flooded street."
WATER_FALLBACK_THRESHOLD = 0.25
WATER_FALLBACK_MAX_FRAC = 0.8
#: Segmenter.zoom: crop = object box + ZOOM_PAD x its size on each side (context for
#: SAM 3, e.g. the car around a wheel), at least ZOOM_MIN_PAD_PX; masks at ZOOM_PX.
ZOOM_PAD = 1.0
ZOOM_MIN_PAD_PX = 12
ZOOM_PX = 1008
ZOOM_MIN_IOU = 0.3
ZOOM_MIN_SCORE = 0.5


def segmenter_id() -> str:
    cfg = json.dumps(["sam3", QUERIES, SAM3_THRESHOLD, MAX_BOXES, "parts", PART_QUERY, "water-fallback",
                      WATER_MIN_FRAC, WATER_FALLBACK, WATER_FALLBACK_THRESHOLD, WATER_FALLBACK_MAX_FRAC])
    return "sam3:" + hashlib.sha256(cfg.encode()).hexdigest()[:8]


@dataclass
class Masks:
    water: np.ndarray        # bool HxW
    ground: np.ndarray       # dry ground: ground minus water minus objects
    objects: np.ndarray      # anything standing in or near the water
    wheels: list[np.ndarray]  # one bool mask per detected wheel / tyre
    instances: list[tuple[str, float, np.ndarray]]  # every object + wheel instance: (phrase, score, mask)
    labels: dict[str, list[str]]  # class -> the phrases that fired, for the record
    parts: list[tuple[str, float, np.ndarray]] = field(default_factory=list)  # PART_QUERY instances
    water_fallback: bool = False  # the water mask came from WATER_FALLBACK


class Segmenter:
    def __init__(self, device: str) -> None:
        import torch
        from transformers import Sam3Model, Sam3Processor
        self.torch, self.device = torch, device
        self.sam_proc = Sam3Processor.from_pretrained(SAM3_ID)
        self.sam = Sam3Model.from_pretrained(SAM3_ID).to(device).eval()

    def instances(self, image, phrases: list[str],
                  threshold: float = SAM3_THRESHOLD) -> list[tuple[str, float, np.ndarray]]:
        """Every instance of every phrase as (phrase, score, mask).
        The image is encoded once and reused for all phrases."""
        img = self.sam_proc(images=image, return_tensors="pt").to(self.device)
        sizes = img["original_sizes"].tolist()
        out_list = []
        with self.torch.inference_mode():
            vision = self.sam.get_vision_features(pixel_values=img["pixel_values"])
            for phrase in phrases:
                text = self.sam_proc(text=phrase, return_tensors="pt").to(self.device)
                out = self.sam(vision_embeds=vision, input_ids=text["input_ids"],
                               attention_mask=text.get("attention_mask"))
                r = self.sam_proc.post_process_instance_segmentation(
                    out, threshold=threshold, mask_threshold=0.5, target_sizes=sizes)[0]
                for score, m in list(zip(r["scores"].tolist(), r["masks"]))[:MAX_BOXES]:
                    out_list.append((phrase, round(score, 3), m.cpu().numpy().astype(bool)))
        return out_list

    def zoom(self, image, mask: np.ndarray, phrase: str):
        """Re-segment one instance on a crop around it. SAM 3 resizes any image to
        1008 x 1008 and predicts masks on a 288 x 288 grid, so on a whole 320-px
        frame one grid cell is ~2 px wide; on a crop the grid is spent on the object.
        The mask comes back at the crop's 1008-px scale (sub-pixel edges in the
        original frame). Prompt = the same phrase + the instance's box (text alone
        scores ~0.1-0.4 on a crop: too little context; with the box ~0.9, tested
        2026-11-18); of the candidates scoring >= ZOOM_MIN_SCORE, the one overlapping
        the original mask most is kept. Returns (mask_hi, scale, (x0, y0), iou) -- original px =
        x0 + hi_px / scale -- or None when no candidate overlaps >= ZOOM_MIN_IOU.
        Zooming adds no image detail: a blurry edge stays blurry."""
        ys, xs = np.nonzero(mask)
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
        box = (x0, y0, x1, y1)
        pad = max(int(ZOOM_PAD * max(x1 - x0, y1 - y0)), ZOOM_MIN_PAD_PX)
        x0, y0 = max(x0 - pad, 0), max(y0 - pad, 0)
        x1, y1 = min(x1 + pad, image.width), min(y1 + pad, image.height)
        crop = image.crop((x0, y0, x1, y1))
        scale = ZOOM_PX / max(x1 - x0, y1 - y0)
        hi = (round((y1 - y0) * scale), round((x1 - x0) * scale))
        inp = self.sam_proc(images=crop, text=phrase, return_tensors="pt",
                            input_boxes=[[[box[0] - x0, box[1] - y0, box[2] - x0, box[3] - y0]]],
                            input_boxes_labels=[[1]]).to(self.device)
        with self.torch.inference_mode():
            out = self.sam(**inp)
        r = self.sam_proc.post_process_instance_segmentation(
            out, threshold=ZOOM_MIN_SCORE, mask_threshold=0.5, target_sizes=[hi])[0]
        ref = mask[y0:y1, x0:x1]
        ri = np.clip((np.arange(hi[0]) / scale).astype(int), 0, ref.shape[0] - 1)
        ci = np.clip((np.arange(hi[1]) / scale).astype(int), 0, ref.shape[1] - 1)
        ref_hi = ref[ri][:, ci]
        best, best_iou = None, 0.0
        for m in r["masks"]:
            m = m.cpu().numpy().astype(bool)
            iou = (m & ref_hi).sum() / max((m | ref_hi).sum(), 1)
            if iou > best_iou:
                best, best_iou = m, float(iou)
        if best is None or best_iou < ZOOM_MIN_IOU:
            return None
        return best, scale, (int(x0), int(y0)), round(best_iou, 3)

    def _class(self, image, query: str) -> list[tuple[str, float, np.ndarray]]:
        return self.instances(image, [p.strip() for p in query.split(".") if p.strip()])

    def _water(self, image) -> tuple[list[tuple[str, float, np.ndarray]], bool]:
        """Water instances, and whether they came from the fallback (see WATER_FALLBACK)."""
        found = self._class(image, QUERIES["water"])
        hw = image.height * image.width
        if found and np.logical_or.reduce([m for _, _, m in found]).sum() >= WATER_MIN_FRAC * hw:
            return found, False
        phrases = [p.strip() for p in WATER_FALLBACK.split(".") if p.strip()]
        fb = [x for x in self.instances(image, phrases, threshold=WATER_FALLBACK_THRESHOLD)
              if x[2].sum() <= WATER_FALLBACK_MAX_FRAC * hw]
        return (fb, True) if fb else (found, False)

    def water_and_objects(self, image) -> tuple[np.ndarray, list[tuple[str, float, np.ndarray]]]:
        """The water mask and object + wheel instances exactly as __call__ makes them, without
        the ground and part queries (slice_frames.py scores many candidate frames with this)."""
        found = {c: self._class(image, QUERIES[c]) for c in ("object", "wheel")}
        found["water"] = self._water(image)[0]
        shape = (image.height, image.width)
        objects = np.logical_or.reduce([m for _, _, m in found["object"] + found["wheel"]]
                                       or [np.zeros(shape, bool)])
        water = np.logical_or.reduce([m for _, _, m in found["water"]] or [np.zeros(shape, bool)]) & ~objects
        return water, [x for x in found["object"] + found["wheel"] if x[2].any()]

    def __call__(self, image) -> Masks:
        h, w = image.height, image.width
        found = {c: self._class(image, q) for c, q in QUERIES.items() if c != "water"}
        found["water"], fallback = self._water(image)
        parts = [x for x in self._class(image, PART_QUERY) if x[2].any()]

        def union(c: str) -> np.ndarray:
            ms = [m for _, _, m in found[c]]
            return np.logical_or.reduce(ms) if ms else np.zeros((h, w), bool)

        objects = union("object") | union("wheel")
        water = union("water") & ~objects
        ground = union("ground") & ~water & ~objects
        return Masks(water=water, ground=ground, objects=objects,
                     wheels=[m for _, _, m in found["wheel"] if m.any()],
                     instances=[x for x in found["object"] + found["wheel"] if x[2].any()],
                     labels={c: sorted({p for p, _, _ in f}) for c, f in found.items()},
                     parts=parts, water_fallback=fallback)
