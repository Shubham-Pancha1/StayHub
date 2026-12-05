import React, { useState } from "react";

const PLACEHOLDER_LOGO_SRC = "/branding/logo-placeholder.svg";

export default function BrandLogo({ size = 38 }) {
  const [imgFailed, setImgFailed] = useState(false);

  if (imgFailed) {
    return (
      <div
        className="brand-mark"
        style={{ width: size, height: size }}
        aria-label="StayHub Logo Placeholder"
      >
        S
      </div>
    );
  }

  return (
    <img
      src={PLACEHOLDER_LOGO_SRC}
      alt="StayHub Logo"
      width={size}
      height={size}
      className="brand-logo-img"
      onError={() => setImgFailed(true)}
    />
  );
}
