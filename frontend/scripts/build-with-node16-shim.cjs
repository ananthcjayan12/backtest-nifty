const crypto = require("crypto");

if (typeof crypto.getRandomValues !== "function" && crypto.webcrypto?.getRandomValues) {
  crypto.getRandomValues = (array) => crypto.webcrypto.getRandomValues(array);
}

import("vite")
  .then(({ build }) => build())
  .catch((error) => {
    console.error(error);
    process.exit(1);
  });
