"""
Phase 2 pipeline — Low-RAM Production Engine with Dynamic ONNX Input Sizing.
"""
import base64
import ctypes
import gc
import os
import cv2
import numpy as np
import onnxruntime as ort

def _trim_memory():
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass

def _find_model(env_name, default_path, fallback_path):
    path = os.getenv(env_name, default_path)
    if not os.path.exists(path) and os.path.exists(fallback_path):
        return fallback_path
    return path

ULCER_MODEL  = _find_model("ULCER_MODEL", "ml_models/dfu_model.onnx", "ml model/dfu_model.onnx")
TISSUE_MODEL = _find_model("TISSUE_MODEL", "ml_models/tissue_model.onnx", "ml model/tissue_model.onnx")
WAGNER_MODEL = _find_model("WAGNER_MODEL", "ml_models/wagner_model.onnx", "ml model/wagner_model.onnx")

MAX_IMAGE_DIM = 800
CLS_GRAN, CLS_SLOUGH, CLS_NECRO = 1, 2, 3
COLORS = np.array([[0,0,0],[255,0,0],[255,255,0],[50,50,50]], dtype=np.uint8)
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD  = np.array([0.229, 0.224, 0.225], dtype=np.float32)
NONE_THR, MILD_THR, MOD_THR = 20, 40, 65

def _get_opts():
    opts = ort.SessionOptions()
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    return opts

def _constrain_size(image):
    h, w = image.shape[:2]
    if max(h, w) > MAX_IMAGE_DIM:
        scale = MAX_IMAGE_DIM / float(max(h, w))
        return cv2.resize(image, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return image

def _preprocess(image, h_target, w_target):
    resized = cv2.resize(image, (w_target, h_target))
    x = resized.astype(np.float32) / 255.0
    x = (x - MEAN) / STD
    res = np.transpose(x, (2, 0, 1))[None].astype(np.float32)
    del resized, x
    return res

def _segment_ulcer(image):
    h, w = image.shape[:2]
    sess = ort.InferenceSession(ULCER_MODEL, _get_opts(), providers=["CPUExecutionProvider"])
    
    in_meta = sess.get_inputs()[0]
    in_h = in_meta.shape[2] if isinstance(in_meta.shape[2], int) and in_meta.shape[2] > 0 else 512
    in_w = in_meta.shape[3] if isinstance(in_meta.shape[3], int) and in_meta.shape[3] > 0 else 512
    
    x = _preprocess(image, in_h, in_w)
    raw = sess.run(None, {in_meta.name: x})[0]
    del sess, x
    _trim_memory()
    
    pred = (1.0 / (1.0 + np.exp(-raw)))[0, 0]
    mask = (pred > 0.50).astype(np.uint8)
    del raw, pred
    
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3,3)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7,7)))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    out = np.zeros_like(mask)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= 100:
            out[labels == i] = 1
    del mask, labels, stats
    
    final_out = cv2.resize(out, (w, h), interpolation=cv2.INTER_NEAREST)
    del out
    _trim_memory()
    return final_out

def _segment_tissue(image, ulcer_mask, padding=40):
    if ulcer_mask.sum() == 0:
        return np.zeros_like(ulcer_mask)
    ys, xs = np.where(ulcer_mask > 0)
    y1, y2 = max(0, ys.min()-padding), min(image.shape[0], ys.max()+padding)
    x1, x2 = max(0, xs.min()-padding), min(image.shape[1], xs.max()+padding)
    crop = image[y1:y2, x1:x2]
    
    sess = ort.InferenceSession(TISSUE_MODEL, _get_opts(), providers=["CPUExecutionProvider"])
    in_meta = sess.get_inputs()[0]
    in_h = in_meta.shape[2] if isinstance(in_meta.shape[2], int) and in_meta.shape[2] > 0 else 512
    in_w = in_meta.shape[3] if isinstance(in_meta.shape[3], int) and in_meta.shape[3] > 0 else 512
    
    x = _preprocess(crop, in_h, in_w)
    logits = sess.run(None, {in_meta.name: x})[0]
    del sess, x, crop
    _trim_memory()
    
    crop_pred = np.argmax(logits, axis=1)[0].astype(np.uint8)
    del logits
    
    crop_pred = cv2.resize(crop_pred, (x2-x1, y2-y1), interpolation=cv2.INTER_NEAREST)
    full = np.zeros_like(ulcer_mask)
    full[y1:y2, x1:x2] = crop_pred
    del crop_pred
    
    roi_bg = (full == 0) & (ulcer_mask == 1)
    if roi_bg.sum() > 0.3 * ulcer_mask.sum():
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        full[roi_bg & (gray < 70)] = CLS_NECRO
        full[roi_bg & (gray >= 70)] = CLS_GRAN
        del gray
    del roi_bg
    _trim_memory()
    return full

def _clean_tissue(tissue_pred, ulcer_mask, image, min_slough=30):
    out = tissue_pred.copy()
    roi = ulcer_mask.astype(bool)
    if roi.sum() == 0:
        return out
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    H, S, V = hsv[:,:,0], hsv[:,:,1], hsv[:,:,2]
    del hsv
    is_slough = (out == CLS_SLOUGH) & roi
    is_deep_red = ((H < 12) | (H > 168)) & (S > 110) & (V > 80)
    out[is_slough & is_deep_red] = CLS_GRAN
    necro_pct  = (out[roi] == CLS_NECRO).sum()  / roi.sum() * 100
    slough_pct = (out[roi] == CLS_SLOUGH).sum() / roi.sum() * 100
    if necro_pct > 40.0 and slough_pct < 12.0:
        out[(out == CLS_SLOUGH) & roi] = CLS_NECRO
    slough_mask = (out == CLS_SLOUGH) & roi
    n, labels, stats, _ = cv2.connectedComponentsWithStats(slough_mask.astype(np.uint8), 8)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < min_slough:
            out[labels == i] = CLS_GRAN
    del labels, stats, slough_mask, is_slough, is_deep_red, H, S, V, roi
    return out

def _predict_wagner(image):
    sess = ort.InferenceSession(WAGNER_MODEL, _get_opts(), providers=["CPUExecutionProvider"])
    in_meta = sess.get_inputs()[0]
    in_h = in_meta.shape[2] if isinstance(in_meta.shape[2], int) and in_meta.shape[2] > 0 else 384
    in_w = in_meta.shape[3] if isinstance(in_meta.shape[3], int) and in_meta.shape[3] > 0 else 384
    
    x = _preprocess(image, in_h, in_w)
    logits = sess.run(None, {in_meta.name: x})[0]
    del sess, x
    _trim_memory()
    
    e_x = np.exp(logits - np.max(logits, axis=1, keepdims=True))
    probs = (e_x / np.sum(e_x, axis=1, keepdims=True))[0]
    del logits, e_x
    
    idx = int(np.argmax(probs))
    grade = idx + 1
    conf = float(probs[idx] * 100)
    info = {
        1: {"title": "Grade 1 — Superficial Ulcer", "description": "Superficial ulcer. Standard wound care."},
        2: {"title": "Grade 2 — Deep Ulcer", "description": "Ulcer extends to deeper tissues. Medical attention needed."},
        3: {"title": "Grade 3 — Deep + Abscess", "description": "Deep infection with abscess. Aggressive treatment needed."},
        4: {"title": "Grade 4 — Localized Gangrene", "description": "Severe: localized necrosis. Surgical debridement needed."},
    }[grade]
    colors = {1:"#f1c40f", 2:"#e67e22", 3:"#d35400", 4:"#c0392b"}
    return {"grade": grade, "confidence": round(conf, 2), "title": info["title"], "description": info["description"], "color": colors[grade]}

def _compute_severity(image, ulcer_mask, tissue_pred):
    upix = ulcer_mask.sum()
    if upix == 0:
        gran = slough = necro = redness = swelling = 0.0
        size_score = 10
    else:
        tin = tissue_pred * ulcer_mask
        gran   = float((tin == CLS_GRAN).sum()   / upix * 100)
        slough = float((tin == CLS_SLOUGH).sum() / upix * 100)
        necro  = float((tin == CLS_NECRO).sum()  / upix * 100)
        del tin
        
        R = image[:,:,0].astype(float); G = image[:,:,1].astype(float); B = image[:,:,2].astype(float)
        reds = np.clip(R[ulcer_mask==1] - (G[ulcer_mask==1]+B[ulcer_mask==1])/2, 0, 255)
        redness = float(np.mean(reds)/255*100) if len(reds) else 0.0
        del reds
        
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25,25))
        surround = cv2.dilate(ulcer_mask, kernel) - ulcer_mask
        swells = np.clip(R[surround==1] - (G[surround==1]+B[surround==1])/2, 0, 255)
        swelling = float(np.mean(swells)/255*100) if len(swells) else 0.0
        del surround, swells, R, G, B
        
        size_pct = (upix / (image.shape[0]*image.shape[1])) * 100
        size_score = 10 if size_pct<1 else 30 if size_pct<5 else 60 if size_pct<10 else 100
        
    tissue_score = min((slough*1.2) + (necro*2.0), 100)
    score = float(np.clip(tissue_score*0.45 + redness*0.375 + swelling*0.375 + size_score*0.15 - gran*0.10, 0, 100))
    override = None
    if necro > 30: score, override = max(score, 75), "High Necrosis → SEVERE"
    elif necro > 15: score, override = max(score, 60), "Mod Necrosis → MODERATE"
    elif slough > 40: score, override = max(score, 65), "High Slough → MODERATE"
    
    if score < NONE_THR:   lbl, col = "NONE INFECTION", "#27ae60"
    elif score < MILD_THR: lbl, col = "MILD INFECTION", "#f1c40f"
    elif score < MOD_THR:  lbl, col = "MODERATE INFECTION", "#e67e22"
    else:                  lbl, col = "SEVERE INFECTION", "#c0392b"
    return {
        "score": round(score, 2), "level": lbl, "color": col, "override": override,
        "features": {
            "Size": size_score, "Swelling": round(swelling, 2), "Redness": round(redness, 2),
            "Necrosis": round(necro, 2), "Slough": round(slough, 2), "Granulation": round(gran, 2),
        },
    }

def _b64_img(rgb):
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80])
    res = "data:image/jpeg;base64," + base64.b64encode(buf).decode()
    del buf
    return res

def _build_overlays(image, ulcer_mask, tissue_pred):
    overlay = image.copy()
    overlay[ulcer_mask == 1] = [255, 0, 0]
    blended = cv2.addWeighted(image, 0.6, overlay, 0.4, 0)
    del overlay
    
    boundary = image.copy()
    contours, _ = cv2.findContours(ulcer_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(boundary, contours, -1, (255, 255, 0), 2)
    
    t_col = COLORS[np.clip(tissue_pred * ulcer_mask, 0, 3)]
    mask_bool = (tissue_pred * ulcer_mask) > 0
    tblend = image.copy()
    tblend[mask_bool] = cv2.addWeighted(image, 0.5, t_col, 0.5, 0)[mask_bool]
    del t_col, mask_bool
    
    mask_rgb = cv2.cvtColor((ulcer_mask * 255).astype(np.uint8), cv2.COLOR_GRAY2RGB)
    
    o_b64 = _b64_img(blended)
    b_b64 = _b64_img(boundary)
    m_b64 = _b64_img(mask_rgb)
    t_b64 = _b64_img(tblend)
    
    del blended, boundary, tblend, mask_rgb
    return o_b64, b_b64, m_b64, t_b64

def analyze(image):
    image = _constrain_size(image)
    ulcer_mask = _segment_ulcer(image)
    tissue_pred = _segment_tissue(image, ulcer_mask)
    tissue_pred = _clean_tissue(tissue_pred, ulcer_mask, image)
    infection = _compute_severity(image, ulcer_mask, tissue_pred)
    wagner = _predict_wagner(image)
    coverage = float(ulcer_mask.sum() / (image.shape[0] * image.shape[1]) * 100)
    
    if coverage == 0: severity = "NO ULCER DETECTED"
    elif coverage < 1: severity = "MILD"
    elif coverage < 5: severity = "MODERATE"
    elif coverage < 15: severity = "SEVERE"
    else: severity = "CRITICAL"
    
    overlay, boundary, mask_png, tissue_png = _build_overlays(image, ulcer_mask, tissue_pred)
    del ulcer_mask, tissue_pred
    _trim_memory()
    
    return {
        "coverage_pct": round(coverage, 3),
        "infection": infection,
        "wagner": wagner,
        "severity_label": severity,
        "features": infection["features"],
        "image_quality": {"ok": True, "warnings": []},
        "images": {"overlay": overlay, "boundary": boundary, "mask": mask_png, "tissue": tissue_png},
    }

def compare_visits(old_data, new_data):
    deltas = {}
    old_g = old_data["wagner"]["grade"]
    new_g = new_data["wagner"]["grade"]
    dw = new_g - old_g
    deltas["wagner"] = {
        "old": old_g, "new": new_g, "delta": dw,
        "trend": "STABLE" if dw == 0 else ("WORSENED" if dw > 0 else "IMPROVED"),
        "icon":  "[=]" if dw == 0 else ("[^]" if dw > 0 else "[v]"),
    }
    di = new_data["infection"]["score"] - old_data["infection"]["score"]
    deltas["infection_score"] = {
        "old": round(old_data["infection"]["score"], 2),
        "new": round(new_data["infection"]["score"], 2),
        "delta": round(di, 2),
        "trend": "STABLE" if abs(di) < 3 else ("WORSENED" if di > 0 else "IMPROVED"),
        "icon":  "[=]" if abs(di) < 3 else ("[^]" if di > 0 else "[v]"),
    }
    old_cov = old_data["coverage_pct"]
    new_cov = new_data["coverage_pct"]
    dc = new_cov - old_cov
    pct_change = ((new_cov - old_cov) / old_cov * 100) if old_cov > 0 else 0
    deltas["coverage_pct"] = {
        "old": round(old_cov, 2), "new": round(new_cov, 2),
        "delta": round(dc, 2), "pct_change": round(pct_change, 2),
        "trend": "STABLE" if abs(dc) < 0.5 else ("WORSENED" if dc > 0 else "IMPROVED"),
        "icon":  "[=]" if abs(dc) < 0.5 else ("[^]" if dc > 0 else "[v]"),
    }
    deltas["features"] = {}
    old_feats = old_data["infection"]["features"]
    new_feats = new_data["infection"]["features"]
    
    for fname in old_feats:
        ov = old_feats[fname]
        nv = new_feats.get(fname, 0.0)
        d = nv - ov
        if fname == "Granulation":
            trend = "STABLE" if abs(d) < 2 else ("IMPROVED" if d > 0 else "WORSENED")
            icon  = "[=]" if abs(d) < 2 else ("[v]" if d > 0 else "[^]")
        else:
            trend = "STABLE" if abs(d) < 2 else ("WORSENED" if d > 0 else "IMPROVED")
            icon  = "[=]" if abs(d) < 2 else ("[^]" if d > 0 else "[v]")
        deltas["features"][fname] = {
            "old": round(ov, 2), "new": round(nv, 2), "delta": round(d, 2),
            "trend": trend, "icon": icon
        }
    worsened = sum(1 for f in deltas["features"].values() if f["trend"] == "WORSENED")
    improved = sum(1 for f in deltas["features"].values() if f["trend"] == "IMPROVED")
    critical_worsening = (deltas["wagner"]["delta"] > 0 or deltas["infection_score"]["delta"] > 15)
    critical_improving = (deltas["wagner"]["delta"] < 0 or deltas["infection_score"]["delta"] < -15)
    if critical_worsening or worsened >= 4:
        verdict = {"status": "DETERIORATING", "color": "#c0392b", "action": "URGENT: See doctor within 24-48 hours. Wound is worsening.", "detail": f"{worsened}/6 features worsened"}
    elif critical_improving or improved >= 4:
        verdict = {"status": "HEALING WELL", "color": "#27ae60", "action": "Continue current treatment. Good progress!", "detail": f"{improved}/6 features improved"}
    elif worsened > improved:
        verdict = {"status": "MILD WORSENING", "color": "#e67e22", "action": "Monitor closely. Book clinic visit within 1 week.", "detail": f"{worsened} worsened vs {improved} improved"}
    elif improved > worsened:
        verdict = {"status": "SLOWLY HEALING", "color": "#f1c40f", "action": "Positive trend. Continue care and monitor.", "detail": f"{improved} improved vs {worsened} worsened"}
    else:
        verdict = {"status": "STABLE", "color": "#3498db", "action": "Condition stable. Continue current care.", "detail": "No significant change"}
    return {"deltas": deltas, "verdict": verdict}














# """
# Phase 2 pipeline — Low-RAM Production Engine with Dynamic ONNX Input Sizing.
# """
# import os, gc, base64
# import numpy as np
# import cv2
# import onnxruntime as ort

# try:
#     import ctypes
#     def _trim_memory():
#         gc.collect()
#         try:
#             ctypes.CDLL("libc.so.6").malloc_trim(0)
#         except Exception:
#             pass
# except Exception:
#     def _trim_memory():
#         gc.collect()

# def _find_model(env_name, default_path, fallback_path):
#     path = os.getenv(env_name, default_path)
#     if not os.path.exists(path) and os.path.exists(fallback_path):
#         return fallback_path
#     return path

# ULCER_MODEL  = _find_model("ULCER_MODEL", "ml_models/dfu_model.onnx", "ml model/dfu_model.onnx")
# TISSUE_MODEL = _find_model("TISSUE_MODEL", "ml_models/tissue_model.onnx", "ml model/tissue_model.onnx")
# WAGNER_MODEL = _find_model("WAGNER_MODEL", "ml_models/wagner_model.onnx", "ml model/wagner_model.onnx")

# MAX_IMAGE_DIM = 800

# CLS_GRAN, CLS_SLOUGH, CLS_NECRO = 1, 2, 3
# COLORS = np.array([[0,0,0],[255,0,0],[255,255,0],[50,50,50]], dtype=np.uint8)
# MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
# STD  = np.array([0.229, 0.224, 0.225], dtype=np.float32)
# NONE_THR, MILD_THR, MOD_THR = 20, 40, 65


# def _get_opts():
#     opts = ort.SessionOptions()
#     opts.enable_cpu_mem_arena = False
#     opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
#     opts.inter_op_num_threads = 1
#     opts.intra_op_num_threads = 1
#     return opts


# def _constrain_size(image):
#     h, w = image.shape[:2]
#     if max(h, w) > MAX_IMAGE_DIM:
#         scale = MAX_IMAGE_DIM / float(max(h, w))
#         return cv2.resize(image, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
#     return image


# def _preprocess(image, h_target, w_target):
#     resized = cv2.resize(image, (w_target, h_target))
#     x = resized.astype(np.float32) / 255.0
#     x = (x - MEAN) / STD
#     return np.transpose(x, (2, 0, 1))[None].astype(np.float32)


# def _segment_ulcer(image):
#     h, w = image.shape[:2]
#     sess = ort.InferenceSession(ULCER_MODEL, _get_opts(), providers=["CPUExecutionProvider"])
    
#     in_meta = sess.get_inputs()[0]
#     in_h = in_meta.shape[2] if isinstance(in_meta.shape[2], int) and in_meta.shape[2] > 0 else 512
#     in_w = in_meta.shape[3] if isinstance(in_meta.shape[3], int) and in_meta.shape[3] > 0 else 512

#     x = _preprocess(image, in_h, in_w)
#     raw = sess.run(None, {in_meta.name: x})[0]
#     del sess
#     _trim_memory()

#     pred = (1.0 / (1.0 + np.exp(-raw)))[0, 0]
#     mask = (pred > 0.50).astype(np.uint8)
    
#     mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3,3)))
#     mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7,7)))
#     n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
#     out = np.zeros_like(mask)
#     for i in range(1, n):
#         if stats[i, cv2.CC_STAT_AREA] >= 100:
#             out[labels == i] = 1
#     return cv2.resize(out, (w, h), interpolation=cv2.INTER_NEAREST)


# def _segment_tissue(image, ulcer_mask, padding=40):
#     if ulcer_mask.sum() == 0:
#         return np.zeros_like(ulcer_mask)
#     ys, xs = np.where(ulcer_mask > 0)
#     y1, y2 = max(0, ys.min()-padding), min(image.shape[0], ys.max()+padding)
#     x1, x2 = max(0, xs.min()-padding), min(image.shape[1], xs.max()+padding)
#     crop = image[y1:y2, x1:x2]

#     sess = ort.InferenceSession(TISSUE_MODEL, _get_opts(), providers=["CPUExecutionProvider"])
#     in_meta = sess.get_inputs()[0]
#     in_h = in_meta.shape[2] if isinstance(in_meta.shape[2], int) and in_meta.shape[2] > 0 else 512
#     in_w = in_meta.shape[3] if isinstance(in_meta.shape[3], int) and in_meta.shape[3] > 0 else 512

#     x = _preprocess(crop, in_h, in_w)
#     logits = sess.run(None, {in_meta.name: x})[0]
#     del sess
#     _trim_memory()

#     crop_pred = np.argmax(logits, axis=1)[0].astype(np.uint8)
#     crop_pred = cv2.resize(crop_pred, (x2-x1, y2-y1), interpolation=cv2.INTER_NEAREST)
#     full = np.zeros_like(ulcer_mask)
#     full[y1:y2, x1:x2] = crop_pred

#     roi_bg = (full == 0) & (ulcer_mask == 1)
#     if roi_bg.sum() > 0.3 * ulcer_mask.sum():
#         gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
#         full[roi_bg & (gray < 70)] = CLS_NECRO
#         full[roi_bg & (gray >= 70)] = CLS_GRAN
#     return full


# def _clean_tissue(tissue_pred, ulcer_mask, image, min_slough=30):
#     out = tissue_pred.copy()
#     roi = ulcer_mask.astype(bool)
#     if roi.sum() == 0:
#         return out
#     hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
#     H, S, V = hsv[:,:,0], hsv[:,:,1], hsv[:,:,2]

#     is_slough = (out == CLS_SLOUGH) & roi
#     is_deep_red = ((H < 12) | (H > 168)) & (S > 110) & (V > 80)
#     out[is_slough & is_deep_red] = CLS_GRAN

#     necro_pct  = (out[roi] == CLS_NECRO).sum()  / roi.sum() * 100
#     slough_pct = (out[roi] == CLS_SLOUGH).sum() / roi.sum() * 100
#     if necro_pct > 40.0 and slough_pct < 12.0:
#         out[(out == CLS_SLOUGH) & roi] = CLS_NECRO

#     slough_mask = (out == CLS_SLOUGH) & roi
#     n, labels, stats, _ = cv2.connectedComponentsWithStats(slough_mask.astype(np.uint8), 8)
#     for i in range(1, n):
#         if stats[i, cv2.CC_STAT_AREA] < min_slough:
#             out[labels == i] = CLS_GRAN
#     return out


# def _predict_wagner(image):
#     sess = ort.InferenceSession(WAGNER_MODEL, _get_opts(), providers=["CPUExecutionProvider"])
#     in_meta = sess.get_inputs()[0]
#     in_h = in_meta.shape[2] if isinstance(in_meta.shape[2], int) and in_meta.shape[2] > 0 else 384
#     in_w = in_meta.shape[3] if isinstance(in_meta.shape[3], int) and in_meta.shape[3] > 0 else 384

#     x = _preprocess(image, in_h, in_w)
#     logits = sess.run(None, {in_meta.name: x})[0]
#     del sess
#     _trim_memory()

#     e_x = np.exp(logits - np.max(logits, axis=1, keepdims=True))
#     probs = (e_x / np.sum(e_x, axis=1, keepdims=True))[0]
#     idx = int(np.argmax(probs))
#     grade = idx + 1
#     conf = float(probs[idx] * 100)
#     info = {
#         1: {"title": "Grade 1 — Superficial Ulcer", "description": "Superficial ulcer. Standard wound care."},
#         2: {"title": "Grade 2 — Deep Ulcer", "description": "Ulcer extends to deeper tissues. Medical attention needed."},
#         3: {"title": "Grade 3 — Deep + Abscess", "description": "Deep infection with abscess. Aggressive treatment needed."},
#         4: {"title": "Grade 4 — Localized Gangrene", "description": "Severe: localized necrosis. Surgical debridement needed."},
#     }[grade]
#     colors = {1:"#f1c40f", 2:"#e67e22", 3:"#d35400", 4:"#c0392b"}
#     return {"grade": grade, "confidence": round(conf, 2), "title": info["title"], "description": info["description"], "color": colors[grade]}


# def _compute_severity(image, ulcer_mask, tissue_pred):
#     upix = ulcer_mask.sum()
#     if upix == 0:
#         gran = slough = necro = redness = swelling = 0.0
#         size_score = 10
#     else:
#         tin = tissue_pred * ulcer_mask
#         gran   = float((tin == CLS_GRAN).sum()   / upix * 100)
#         slough = float((tin == CLS_SLOUGH).sum() / upix * 100)
#         necro  = float((tin == CLS_NECRO).sum()  / upix * 100)

#         R = image[:,:,0].astype(float); G = image[:,:,1].astype(float); B = image[:,:,2].astype(float)
#         reds = np.clip(R[ulcer_mask==1] - (G[ulcer_mask==1]+B[ulcer_mask==1])/2, 0, 255)
#         redness = float(np.mean(reds)/255*100) if len(reds) else 0.0

#         kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25,25))
#         surround = cv2.dilate(ulcer_mask, kernel) - ulcer_mask
#         swells = np.clip(R[surround==1] - (G[surround==1]+B[surround==1])/2, 0, 255)
#         swelling = float(np.mean(swells)/255*100) if len(swells) else 0.0

#         size_pct = (upix / (image.shape[0]*image.shape[1])) * 100
#         size_score = 10 if size_pct<1 else 30 if size_pct<5 else 60 if size_pct<10 else 100

#     tissue_score = min((slough*1.2) + (necro*2.0), 100)
#     score = float(np.clip(tissue_score*0.45 + redness*0.375 + swelling*0.375 + size_score*0.15 - gran*0.10, 0, 100))

#     override = None
#     if necro > 30: score, override = max(score, 75), "High Necrosis → SEVERE"
#     elif necro > 15: score, override = max(score, 60), "Mod Necrosis → MODERATE"
#     elif slough > 40: score, override = max(score, 65), "High Slough → MODERATE"

#     if score < NONE_THR:   lbl, col = "NONE INFECTION", "#27ae60"
#     elif score < MILD_THR: lbl, col = "MILD INFECTION", "#f1c40f"
#     elif score < MOD_THR:  lbl, col = "MODERATE INFECTION", "#e67e22"
#     else:                  lbl, col = "SEVERE INFECTION", "#c0392b"

#     return {
#         "score": round(score, 2), "level": lbl, "color": col, "override": override,
#         "features": {
#             "Size": size_score, "Swelling": round(swelling, 2), "Redness": round(redness, 2),
#             "Necrosis": round(necro, 2), "Slough": round(slough, 2), "Granulation": round(gran, 2),
#         },
#     }


# def _b64_img(rgb):
#     ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 85])
#     return "data:image/jpeg;base64," + base64.b64encode(buf).decode()


# def _build_overlays(image, ulcer_mask, tissue_pred):
#     overlay = image.copy()
#     overlay[ulcer_mask == 1] = [255, 0, 0]
#     blended = cv2.addWeighted(image, 0.6, overlay, 0.4, 0)

#     boundary = image.copy()
#     contours, _ = cv2.findContours(ulcer_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
#     cv2.drawContours(boundary, contours, -1, (255, 255, 0), 2)

#     t_col = COLORS[np.clip(tissue_pred * ulcer_mask, 0, 3)]
#     mask_bool = (tissue_pred * ulcer_mask) > 0
#     tblend = image.copy()
#     tblend[mask_bool] = cv2.addWeighted(image, 0.5, t_col, 0.5, 0)[mask_bool]

#     mask_rgb = cv2.cvtColor((ulcer_mask * 255).astype(np.uint8), cv2.COLOR_GRAY2RGB)
#     return _b64_img(blended), _b64_img(boundary), _b64_img(mask_rgb), _b64_img(tblend)


# def analyze(image):
#     image = _constrain_size(image)
#     ulcer_mask = _segment_ulcer(image)
#     tissue_pred = _segment_tissue(image, ulcer_mask)
#     tissue_pred = _clean_tissue(tissue_pred, ulcer_mask, image)

#     infection = _compute_severity(image, ulcer_mask, tissue_pred)
#     wagner = _predict_wagner(image)
#     coverage = float(ulcer_mask.sum() / (image.shape[0] * image.shape[1]) * 100)
    
#     if coverage == 0: severity = "NO ULCER DETECTED"
#     elif coverage < 1: severity = "MILD"
#     elif coverage < 5: severity = "MODERATE"
#     elif coverage < 15: severity = "SEVERE"
#     else: severity = "CRITICAL"

#     overlay, boundary, mask_png, tissue_png = _build_overlays(image, ulcer_mask, tissue_pred)
#     _trim_memory()

#     return {
#         "coverage_pct": round(coverage, 3),
#         "infection": infection,
#         "wagner": wagner,
#         "severity_label": severity,
#         "features": infection["features"],
#         "image_quality": {"ok": True, "warnings": []},
#         "images": {"overlay": overlay, "boundary": boundary, "mask": mask_png, "tissue": tissue_png},
#     }


# def compare_visits(old_data, new_data):
#     deltas = {}
#     old_g = old_data["wagner"]["grade"]
#     new_g = new_data["wagner"]["grade"]
#     dw = new_g - old_g
#     deltas["wagner"] = {
#         "old": old_g, "new": new_g, "delta": dw,
#         "trend": "STABLE" if dw == 0 else ("WORSENED" if dw > 0 else "IMPROVED"),
#         "icon":  "[=]" if dw == 0 else ("[^]" if dw > 0 else "[v]"),
#     }

#     di = new_data["infection"]["score"] - old_data["infection"]["score"]
#     deltas["infection_score"] = {
#         "old": round(old_data["infection"]["score"], 2),
#         "new": round(new_data["infection"]["score"], 2),
#         "delta": round(di, 2),
#         "trend": "STABLE" if abs(di) < 3 else ("WORSENED" if di > 0 else "IMPROVED"),
#         "icon":  "[=]" if abs(di) < 3 else ("[^]" if di > 0 else "[v]"),
#     }

#     old_cov = old_data["coverage_pct"]
#     new_cov = new_data["coverage_pct"]
#     dc = new_cov - old_cov
#     pct_change = ((new_cov - old_cov) / old_cov * 100) if old_cov > 0 else 0
#     deltas["coverage_pct"] = {
#         "old": round(old_cov, 2), "new": round(new_cov, 2),
#         "delta": round(dc, 2), "pct_change": round(pct_change, 2),
#         "trend": "STABLE" if abs(dc) < 0.5 else ("WORSENED" if dc > 0 else "IMPROVED"),
#         "icon":  "[=]" if abs(dc) < 0.5 else ("[^]" if dc > 0 else "[v]"),
#     }

#     deltas["features"] = {}
#     old_feats = old_data["infection"]["features"]
#     new_feats = new_data["infection"]["features"]
    
#     for fname in old_feats:
#         ov = old_feats[fname]
#         nv = new_feats.get(fname, 0.0)
#         d = nv - ov
#         if fname == "Granulation":
#             trend = "STABLE" if abs(d) < 2 else ("IMPROVED" if d > 0 else "WORSENED")
#             icon  = "[=]" if abs(d) < 2 else ("[v]" if d > 0 else "[^]")
#         else:
#             trend = "STABLE" if abs(d) < 2 else ("WORSENED" if d > 0 else "IMPROVED")
#             icon  = "[=]" if abs(d) < 2 else ("[^]" if d > 0 else "[v]")
#         deltas["features"][fname] = {
#             "old": round(ov, 2), "new": round(nv, 2), "delta": round(d, 2),
#             "trend": trend, "icon": icon
#         }

#     worsened = sum(1 for f in deltas["features"].values() if f["trend"] == "WORSENED")
#     improved = sum(1 for f in deltas["features"].values() if f["trend"] == "IMPROVED")
#     critical_worsening = (deltas["wagner"]["delta"] > 0 or deltas["infection_score"]["delta"] > 15)
#     critical_improving = (deltas["wagner"]["delta"] < 0 or deltas["infection_score"]["delta"] < -15)

#     if critical_worsening or worsened >= 4:
#         verdict = {"status": "DETERIORATING", "color": "#c0392b", "action": "URGENT: See doctor within 24-48 hours. Wound is worsening.", "detail": f"{worsened}/6 features worsened"}
#     elif critical_improving or improved >= 4:
#         verdict = {"status": "HEALING WELL", "color": "#27ae60", "action": "Continue current treatment. Good progress!", "detail": f"{improved}/6 features improved"}
#     elif worsened > improved:
#         verdict = {"status": "MILD WORSENING", "color": "#e67e22", "action": "Monitor closely. Book clinic visit within 1 week.", "detail": f"{worsened} worsened vs {improved} improved"}
#     elif improved > worsened:
#         verdict = {"status": "SLOWLY HEALING", "color": "#f1c40f", "action": "Positive trend. Continue care and monitor.", "detail": f"{improved} improved vs {worsened} worsened"}
#     else:
#         verdict = {"status": "STABLE", "color": "#3498db", "action": "Condition stable. Continue current care.", "detail": "No significant change"}

#     return {"deltas": deltas, "verdict": verdict}








