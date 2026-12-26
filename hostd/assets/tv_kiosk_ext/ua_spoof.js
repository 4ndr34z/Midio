(function () {
  "use strict";

  const DESKTOP_UA =
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36";
  const DESKTOP_APP_VER =
    "5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36";

  const brands = [
    { brand: "Google Chrome", version: "156" },
    { brand: "Chromium", version: "156" },
    { brand: "Not:A-Brand", version: "24" },
  ];
  const fullVersionList = [
    { brand: "Google Chrome", version: "156.0.8078.159" },
    { brand: "Chromium", version: "156.0.8078.159" },
    { brand: "Not:A-Brand", version: "24.0.0.0" },
  ];

  const fakeUaData = {
    brands,
    mobile: false,
    platform: "Linux",
    getHighEntropyValues: async function (hints) {
      const out = {
        brands,
        mobile: false,
        platform: "Linux",
      };
      const list = Array.isArray(hints) ? hints : [];
      if (list.includes("architecture")) out.architecture = "x86";
      if (list.includes("bitness")) out.bitness = "64";
      if (list.includes("model")) out.model = "";
      if (list.includes("platformVersion")) out.platformVersion = "6.12.0";
      if (list.includes("uaFullVersion")) out.uaFullVersion = "156.0.8078.159";
      if (list.includes("fullVersionList")) out.fullVersionList = fullVersionList;
      if (list.includes("wow64")) out.wow64 = false;
      return out;
    },
    toJSON: function () {
      return { brands, mobile: false, platform: "Linux" };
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
    defineNav("userAgent", DESKTOP_UA);
    defineNav("appVersion", DESKTOP_APP_VER);
    defineNav("platform", "Linux x86_64");
    defineNav("vendor", "Google Inc.");
    defineNav("maxTouchPoints", 0);
    defineNav("userAgentData", fakeUaData);
  } catch (_err) {
    // Stille fallback
  }
})();
