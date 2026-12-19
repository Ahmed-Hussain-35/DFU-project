const {useState,useEffect,useCallback} = React;
const API = "";
const FEATURE_MAX = {Redness:100,Necrosis:100,Pus:100,Slough:100,Granulation:100,Swelling:100,Irregularity:100,Size:100};
const FEATURE_TINT = {Redness:"#e05c5c",Necrosis:"#333",Pus:"#e0b64a",Slough:"#f1c40f",Granulation:"#e74c3c",Swelling:"#d98a4a",Irregularity:"#7aa0c0",Size:"#38c2b6"};

const stripEmoji = (str) => {
  if (typeof str !== 'string') return str;
  return str.replace(/[\u{1F600}-\u{1F64F}\u{1F300}-\u{1F5FF}\u{1F680}-\u{1F6FF}\u{1F700}-\u{1F77F}\u{1F780}-\u{1F7FF}\u{1F800}-\u{1F8FF}\u{1F900}-\u{1F9FF}\u{1FA00}-\u{1FA6F}\u{1FA70}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{2300}-\u{23FF}]/gu, '').trim();
};

const getQueryParam = (key) => new URLSearchParams(window.location.search).get(key);

const syncRoute = (params, { replace = false } = {}) => {
  const qs = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
  });
  const s = qs.toString();
  const next = window.location.pathname + (s ? `?${s}` : "");
  const cur = window.location.pathname + window.location.search;
  if (next === cur) return;
  if (replace) window.history.replaceState(null, "", next);
  else window.history.pushState(null, "", next);
};

