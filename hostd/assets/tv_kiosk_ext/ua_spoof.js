(function () {
  "use strict";

  const WIN_UA =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36";
  const WIN_APP_VER =
    "5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36";

  const brands = [
    { brand: "Chromium", version: "134" },
    { brand: "Google Chrome", version: "134" },
    { brand: "Not:A-Brand", version: "24" },
  ];
  const fullVersionList = [
    { brand: "Chromium", version: "134.0.6998.89" },
    { brand: "Google Chrome", version: "134.0.6998.89" },
    { brand: "Not:A-Brand", version: "24.0.0.0" },
  ];

  const fakeUaData = {
    brands,
    mobile: false,
    platform: "Windows",
    getHighEntropyValues: async function (hints) {
      const out = {
        brands,
        mobile: false,
        platform: "Windows",
      };
      const list = Array.isArray(hints) ? hints : [];
      if (list.includes("architecture")) out.architecture = "x86";
      if (list.includes("bitness")) out.bitness = "64";
      if (list.includes("model")) out.model = "";
      if (list.includes("platformVersion")) out.platformVersion = "15.0.0";
      if (list.includes("uaFullVersion")) out.uaFullVersion = "134.0.6998.89";
      if (list.includes("fullVersionList")) out.fullVersionList = fullVersionList;
      if (list.includes("wow64")) out.wow64 = false;
      return out;
    },
    toJSON: function () {
      return { brands, mobile: false, platform: "Windows" };
    },
  };

  try {
    const navProto = Object.getPrototypeOf(navigator);
    const defineNav = (prop, val) => {
      try {
        Object.defineProperty(navProto, prop, {
          get: () => val,
          configurable: true,
        });
      } catch (_e) {
        // Ignorer skrivebeskyttet prototype i eldre rammer
      }
    };
    defineNav("userAgent", WIN_UA);
    defineNav("appVersion", WIN_APP_VER);
    defineNav("platform", "Win32");
    defineNav("vendor", "Google Inc.");
    defineNav("oscpu", "Windows NT 10.0; Win64; x64");
    defineNav("maxTouchPoints", 0);
    defineNav("userAgentData", fakeUaData);
  } catch (_err) {
    // Stille fallback
  }
})();
