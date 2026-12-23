"use client";

import type { PetMood } from "@/lib/api";
import { LeafIcon } from "./Icons";

type Props = {
  mood: PetMood;
  tucked: boolean;
  bubbleText: string | null;
  onToggleZen: () => void;
};

/** Phebi — cute axolotl action figure (tiny body, raised arms, feathery gills,
 *  head sprout). Mood changes arms/eyes/mouth; fills use palette tokens so it
 *  recolours instantly with theme changes. No horn-like shapes. */
export default function PetCompanion({ mood, tucked, bubbleText, onToggleZen }: Props) {
  if (tucked) {
    return (
      <div className="pet-wrap">
        <button
          type="button"
          className="pet-tab surface-card"
          onClick={onToggleZen}
          title="Show Phebi"
          aria-label="Show Phebi"
        >
          <LeafIcon size={15} />
        </button>
      </div>
    );
  }

  const arms =
    mood === "celebrating" ? (
      <g stroke="var(--text-primary)" strokeWidth="4" strokeLinecap="round" fill="none">
        <path d="M24 47 C16 41, 13 34, 16 28" />
        <path d="M48 47 C56 41, 59 34, 56 28" />
        <circle cx="16" cy="26" r="3.4" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="2" />
        <circle cx="56" cy="26" r="3.4" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="2" />
      </g>
    ) : mood === "concerned" || mood === "thinking" ? (
      <g stroke="var(--text-primary)" strokeWidth="4" strokeLinecap="round" fill="none">
        <path d="M24 50 C18 54, 16 58, 18 61" />
        <path d="M48 49 C54 48, 55 44, 49 42" />
        <circle cx="49" cy="41" r="3.2" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="2" />
      </g>
    ) : (
      <g stroke="var(--text-primary)" strokeWidth="4" strokeLinecap="round" fill="none">
        <path d="M24 50 C18 53, 15 56, 16 60" />
        <path d="M48 47 C54 43, 57 39, 57 34" />
        <circle cx="57" cy="32" r="3.2" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="2" />
      </g>
    );

  const eyes =
    mood === "celebrating" ? (
      <g stroke="var(--text-primary)" strokeWidth="2.2" strokeLinecap="round" fill="none">
        <path d="M24 32 q3.5 -3.5 7 0" />
        <path d="M41 32 q3.5 -3.5 7 0" />
      </g>
    ) : mood === "concerned" ? (
      <>
        <g fill="var(--text-primary)">
          <circle cx="27" cy="33" r="2.7" />
          <circle cx="45" cy="33" r="2.7" />
        </g>
        <g stroke="var(--text-primary)" strokeWidth="1.8" strokeLinecap="round">
          <path d="M22.5 27.5 L31 29.5" />
          <path d="M49.5 27.5 L41 29.5" />
        </g>
      </>
    ) : mood === "thinking" ? (
      <>
        <g fill="var(--text-primary)">
          <circle cx="28" cy="30.5" r="2.9" />
          <circle cx="44" cy="30.5" r="2.9" />
          <circle cx="29" cy="29.4" r="1" fill="var(--surface)" />
          <circle cx="45" cy="29.4" r="1" fill="var(--surface)" />
        </g>
        <path d="M23 25.5 q4 -2 8 -0.6" fill="none" stroke="var(--text-primary)" strokeWidth="1.8" strokeLinecap="round" />
      </>
    ) : (
      <g fill="var(--text-primary)">
        <circle cx="27" cy="32.5" r="3.2" />
        <circle cx="45" cy="32.5" r="3.2" />
        <circle cx="28.1" cy="31.3" r="1.1" fill="var(--surface)" />
        <circle cx="46.1" cy="31.3" r="1.1" fill="var(--surface)" />
      </g>
    );

  const mouth =
    mood === "celebrating" ? (
      <>
        <path d="M30 39.5 q6 6 12 0 q-6 2.4 -12 0 Z" fill="var(--text-primary)" />
        <ellipse cx="36" cy="42.2" rx="2.6" ry="1.3" fill="var(--accent-user)" opacity="0.75" />
      </>
    ) : mood === "concerned" ? (
      <path d="M29 42 q3.5 -2.2 7 0 q3.5 2.2 7 0" fill="none" stroke="var(--text-primary)" strokeWidth="1.9" strokeLinecap="round" />
    ) : mood === "thinking" ? (
      <circle cx="36" cy="41.5" r="2.1" fill="none" stroke="var(--text-primary)" strokeWidth="1.8" />
    ) : (
      <path d="M29.5 40 q6.5 5 13 0" fill="none" stroke="var(--text-primary)" strokeWidth="2" strokeLinecap="round" />
    );

  return (
    <div className="pet-wrap">
      {bubbleText ? <div className="pet-bubble surface-card">{bubbleText}</div> : null}
      <button
        type="button"
        className="pet-btn"
        onClick={onToggleZen}
        title="Tuck Phebi away (Zen)"
        aria-label="Tuck Phebi away"
      >
        <span className="pet-zen">
          <LeafIcon size={11} />
        </span>
        <svg className={`pet-svg pet--${mood}`} viewBox="0 0 72 72" aria-hidden="true">
          {/* tail */}
          <path
            d="M47 52 C59 55, 64 46, 56 41 C60 47, 58 51, 47 52 Z"
            fill="var(--surface)"
            stroke="var(--text-primary)"
            strokeWidth="1.5"
          />
          {/* feet */}
          <ellipse cx="28" cy="64" rx="5.2" ry="3" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="1.4" />
          <ellipse cx="44" cy="64" rx="5.2" ry="3" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="1.4" />
          {/* body */}
          <ellipse cx="36" cy="51" rx="14.5" ry="12" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="2.2" />
          <ellipse cx="36" cy="53.5" rx="8" ry="7" fill="var(--bg-from)" />
          {arms}
          {/* feathery gills (drooping arcs, not horns) */}
          <g stroke="var(--text-primary)" strokeLinecap="round" fill="none" opacity="0.5">
            <path d="M19 28 C11 25, 6 29, 8 35" strokeWidth="3.2" />
            <path d="M17.5 34.5 C9.5 33.5, 5.5 38.5, 8 44" strokeWidth="3.2" />
            <path d="M19.5 40.5 C12.5 42, 10.5 47, 13.5 51.5" strokeWidth="3" />
            <path d="M53 28 C61 25, 66 29, 64 35" strokeWidth="3.2" />
            <path d="M54.5 34.5 C62.5 33.5, 66.5 38.5, 64 44" strokeWidth="3.2" />
            <path d="M52.5 40.5 C59.5 42, 61.5 47, 58.5 51.5" strokeWidth="3" />
            <path d="M15 31 C11 30, 9 32, 10 35.5" strokeWidth="1.6" opacity="0.6" />
            <path d="M57 31 C61 30, 63 32, 62 35.5" strokeWidth="1.6" opacity="0.6" />
          </g>
          {/* head */}
          <ellipse cx="36" cy="32" rx="20" ry="17" fill="var(--surface)" stroke="var(--text-primary)" strokeWidth="2.2" />
          {/* sprout on top */}
          <path d="M36 15.5 C36 11.5, 36.5 9, 38.5 6.5" fill="none" stroke="var(--text-primary)" strokeWidth="2" strokeLinecap="round" />
          <path d="M38.5 6.5 C34 2.8, 29.5 3.4, 28.3 7.4 C32 9.3, 36.2 9, 38.5 6.5 Z" fill="var(--accent-user)" opacity="0.85" />
          <path d="M38.5 6.5 C42.4 2.9, 46.8 3.6, 47.9 7.5 C44.2 9.4, 40.4 9, 38.5 6.5 Z" fill="var(--accent-user)" opacity="0.55" />
          {eyes}
          {/* cheeks */}
          <ellipse cx="21.5" cy="39" rx="3.1" ry="2" fill="var(--accent-user)" opacity="0.38" />
          <ellipse cx="50.5" cy="39" rx="3.1" ry="2" fill="var(--accent-user)" opacity="0.38" />
          {mouth}
          {/* scarf */}
          <path d="M25 45.5 C31 48.5, 41 48.5, 47 45.5" fill="none" stroke="var(--text-primary)" strokeWidth="4" strokeLinecap="round" />
          <path d="M45 46.5 L52.5 55.5 L48.2 57.6 L42.2 49.2 Z" fill="var(--accent-user)" opacity="0.9" />
          {mood === "celebrating" ? (
            <g stroke="var(--text-primary)" strokeWidth="1.9" strokeLinecap="round">
              <path d="M10 8 v5 M7.5 10.5 h5" />
              <path d="M62 6 v5 M59.5 8.5 h5" />
              <path d="M66 18 v4 M64 20 h4" />
            </g>
          ) : null}
        </svg>
      </button>
    </div>
  );
}
