import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        paper: "#F7F7F4",
        surface: "#FFFFFF",
        ink: "#18181B",
        muted: "#52525B",
        subtle: "#71717A",
        rule: "#DFDFD8",
        doh: "#006B3F",
        dohSoft: "#EDF5F0",
        motorway: "#1D4ED8",
        motorwaySoft: "#EFF6FF",
        roadwork: "#B45309",
        roadworkSoft: "#FEF6E7",
        alert: "#B91C1C",
        alertSoft: "#FEF2F2",
      },
      fontFamily: {
        sans: [
          "Anuphan",
          "Noto Sans Thai",
          "Thonburi",
          "-apple-system",
          "BlinkMacSystemFont",
          "sans-serif",
        ],
        mono: [
          "IBM Plex Mono",
          "SF Mono",
          "Menlo",
          "Monaco",
          "Consolas",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};

export default config;
