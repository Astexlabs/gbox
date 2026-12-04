import Link from "next/link";
import FuzzyText from "./FuzzyText";

export default function NotFound() {
  return (
    <main className="not-found">
      <FuzzyText fontSize="clamp(6rem, 20vw, 14rem)" baseIntensity={0.2} hoverIntensity={0.5} intro>
        404
      </FuzzyText>
      <h1>Page not found.</h1>
      <p>This page doesn&apos;t exist or has moved.</p>
      <Link className="button primary" href="/">Back to gbox</Link>
    </main>
  );
}
