/* =====================================================================
   API (every call goes to an existing backend route)
   ===================================================================== */
function detailText(d) {
  if (!d) return "";
  const x = d.detail;
  if (typeof x === "string") return x;
  if (Array.isArray(x)) {
    return x.map((i) => {
      const loc = Array.isArray(i.loc) ? i.loc.filter((v) => v !== "body").join(".") : "";
      return (loc ? loc + ": " : "") + (i.msg || "invalid value");
    }).join("; ");
  }
  return "";
}
let csrfToken = "";
let unauthorizedHandler = null;

export const API = {
  setCsrfToken(token) {
    csrfToken = typeof token === "string" ? token : "";
  },
  setUnauthorizedHandler(handler) {
    unauthorizedHandler = typeof handler === "function" ? handler : null;
  },
  async call(method, url, body, extraHeaders, formData) {
    const opt = { method: method, headers: {} };
    if (body !== undefined) {
      if (formData) opt.body = body;
      else { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    }
    if (!["GET", "HEAD", "OPTIONS"].includes(String(method).toUpperCase()) && csrfToken) {
      opt.headers["X-CSRF-Token"] = csrfToken;
    }
    if (extraHeaders) Object.assign(opt.headers, extraHeaders);
    let res;
    try { res = await fetch(url, opt); } catch (e) { throw new Error("Cannot reach the MyMoney server. Is it running?"); }
    let data = null;
    try { data = await res.json(); } catch (e) { /* no JSON body */ }
    if (!res.ok) {
      if (res.status === 401 && !String(url).startsWith("/api/auth/")) {
        csrfToken = "";
        if (unauthorizedHandler && typeof window !== "undefined") {
          window.setTimeout(unauthorizedHandler, 0);
        }
      }
      const error = new Error(detailText(data) || "Request failed (" + res.status + ")");
      error.status = res.status;
      throw error;
    }
    return data;
  },
  get(u) { return API.call("GET", u); },
  post(u, b, headers) { return API.call("POST", u, b, headers); },
  put(u, b) { return API.call("PUT", u, b); },
  del(u) { return API.call("DELETE", u); },
  upload(u, form) { return API.call("POST", u, form, undefined, true); }
};
