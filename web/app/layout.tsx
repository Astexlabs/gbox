import type { Metadata } from "next";
import { Analytics } from "@vercel/analytics/next";
import { SpeedInsights } from "@vercel/speed-insights/next";
import { Toaster } from "sonner";
import "./globals.css";

export const metadata: Metadata = {
  title: "gbox — Lightning AI, Colab, and Kaggle over SSH and Rex",
  description:
    "Spawn and connect to Lightning AI, Google Colab, and Kaggle GPU/vCPU boxes over SSH, Superlogical Rex, and Tailscale exit nodes with one command.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>
        {children}
        <Toaster
          theme="dark"
          position="bottom-center"
          toastOptions={{
            style: {
              background: "#20221e",
              borderColor: "var(--line)",
              color: "var(--ink)",
              fontFamily: "inherit",
            },
          }}
        />
        <Analytics />
        <SpeedInsights />
      </body>
    </html>
  );
}
