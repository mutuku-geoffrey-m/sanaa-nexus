"""
core/orchestrator.py
--------------------
Route-and-Solve Agent Engine for Sanaa Nexus — powered by Google Gemini.

Architecture
------------
This module implements a Route-and-Solve agent topology:

  1. INTENT ROUTER  (_route_intent)
     Categorises the incoming brief into a canonical campaign type using
     keyword heuristics.  The route tag determines which specialist sub-agent
     prompt template is selected downstream.

  2. GUARDIAN GATE  (_guardian_check)
     Safety screening intercept point — currently a pass-through; plug in
     additional safety logic here when required.

  3. GENERATION AGENT  (_live_process / _build_mock_blueprint)
     Executes the Gemini generation call (live) or returns a fully-validated
     deterministic CreativeBlueprint (offline).

  4. PYDANTIC VALIDATION GATE
     All output — mock or live — is run through the CreativeBlueprint Pydantic
     v2 contract layer before leaving this module.  Structural violations are
     caught here, never in the Flask routing layer.

Fail-safe guarantee
-------------------
OFFLINE_MOCK_MODE is checked at two points (class init and process_brief entry)
so no network I/O ever occurs when credentials are absent.

SDK
---
Uses the current google-genai SDK (google.genai v2), not the deprecated
google.generativeai package.
"""

import json
import logging
import re

from google import genai
from google.genai import types, errors as genai_errors

from config.settings import Settings
from core.models import AssetRequirement, CreativeBlueprint, NarrativeNode

logger = logging.getLogger(__name__)

# ── Intent route taxonomy ────────────────────────────────────────────────────
_ROUTE_KEYWORDS: dict[str, list[str]] = {
    "social_campaign": [
        "social", "instagram", "tiktok", "facebook", "twitter", "reels",
        "influencer", "ugc", "viral", "hashtag", "awareness",
    ],
    "video_production": [
        "video", "film", "ad", "commercial", "tvc", "60-second", "30-second",
        "youtube", "pre-roll", "cinematic", "montage", "voiceover", "VO",
    ],
    "audio_ad": [
        "radio", "podcast", "audio", "jingle", "sound", "fm", "spot",
        "narration", "sonic",
    ],
    "brand_identity": [
        "brand", "identity", "logo", "guidelines", "palette", "typography",
        "tone of voice", "manifesto", "positioning",
    ],
}

# ── Strict JSON schema embedded in system prompt ─────────────────────────────
_SCHEMA_DESCRIPTION = """\
You must return ONLY a single valid JSON object. No markdown fences, no prose, no explanation.
The JSON must conform exactly to this schema:

{
  "project_title": "<string: campaign name>",
  "target_audience": "<string: primary demographic descriptor>",
  "narrative_nodes": [
    {
      "node_id": "<string: unique identifier, e.g. node_001>",
      "theme": "<string: overarching creative or emotional theme>",
      "content": "<string: detailed narrative body, copy direction, or scene description>",
      "assets": [
        {
          "asset_type": "<one of: audio_cue | visual_render | ui_element | script_block>",
          "description": "<string: production specification for this asset>",
          "temporal_marker": "<string: timecode e.g. 0:00-0:08, or null>"
        }
      ]
    }
  ]
}

Rules:
- Every node_id must be unique across the entire narrative_nodes array.
- Every node must contain at least one asset.
- asset_type must be exactly one of the four literal values shown above.
- temporal_marker may be null if no timecode applies.
- Generate at least 3 and at most 5 narrative_nodes.
- Return ONLY the JSON object. No text before or after it.
"""


class CreativeOrchestrator:
    """
    Route-and-Solve Agent orchestrator backed by Google Gemini.

    Pipeline stages
    ---------------
    process_brief(raw_brief)
        └─► _route_intent(brief)              # Stage 1: intent classification
            └─► [mock / live branch]
                ├─► _build_mock_blueprint()       # offline path
                └─► _live_process(brief, route)   # live path
                    ├─► _build_prompt(brief, route)
                    ├─► _call_gemini(prompt)
                    ├─► _strip_fences(output)
                    └─► Pydantic CreativeBlueprint(**parsed)
    """

    GEMINI_MODEL: str = Settings.GEMINI_MODEL

    def __init__(self) -> None:
        self.mock_mode: bool = Settings.OFFLINE_MOCK_MODE
        self._client: genai.Client | None = None

        if not self.mock_mode:
            self._init_gemini_client()

        logger.info(
            "[ORCHESTRATOR] Route-and-Solve Agent initialised. "
            "model=%s mock_mode=%s",
            self.GEMINI_MODEL,
            self.mock_mode,
        )

    def _init_gemini_client(self) -> None:
        """Instantiate the google.genai Client with the API key from Settings."""
        self._client = genai.Client(api_key=Settings.GEMINI_API_KEY)
        logger.info("[ORCHESTRATOR] Gemini client created. model=%s", self.GEMINI_MODEL)

    # ──────────────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────────────

    def process_brief(self, raw_brief: str) -> dict:
        """
        Entry point for the Route-and-Solve pipeline.

        Stage 1 — Intent routing: classify the brief into a campaign type.
        Stage 2 — Generation: produce a Pydantic-validated CreativeBlueprint.

        Parameters
        ----------
        raw_brief : Free-form text describing the creative campaign.

        Returns
        -------
        dict
            On success : serialised CreativeBlueprint via .model_dump(),
                         augmented with 'route' key showing the intent label.
            On failure : {"success": False, "error": "...", "stage": "..."}
        """
        # ── Stage 1: Intent routing ───────────────────────────────────────
        route = self._route_intent(raw_brief)
        logger.info(
            "[ORCHESTRATOR] Intent routed. route=%s brief_length=%d",
            route,
            len(raw_brief),
        )

        # ── FAIL-SAFE MOCK INTERCEPT ──────────────────────────────────────
        if Settings.OFFLINE_MOCK_MODE or not Settings.GEMINI_API_KEY or \
                Settings.GEMINI_API_KEY == "pending_gemini_api_key":
            blueprint = self._build_mock_blueprint()
            result = blueprint.model_dump()
            result["route"] = route
            return result

        return self._live_process(raw_brief, route)

    # ──────────────────────────────────────────────────────────────────────
    # Route-and-Solve: Intent Router
    # ──────────────────────────────────────────────────────────────────────

    def _route_intent(self, brief: str) -> str:
        """
        Classify the brief into a canonical campaign route via keyword scoring.

        Returns
        -------
        str
            One of: 'video_production', 'social_campaign', 'audio_ad',
            'brand_identity', or 'general_campaign' (default fallback).
        """
        brief_lower = brief.lower()
        scores: dict[str, int] = {route: 0 for route in _ROUTE_KEYWORDS}

        for route, keywords in _ROUTE_KEYWORDS.items():
            for kw in keywords:
                if kw.lower() in brief_lower:
                    scores[route] += 1

        best_route = max(scores, key=lambda r: scores[r])

        if scores[best_route] == 0:
            best_route = "general_campaign"

        logger.info(
            "[ORCHESTRATOR] _route_intent scores=%s → selected=%s",
            scores,
            best_route,
        )
        return best_route

    # ──────────────────────────────────────────────────────────────────────
    # Private helpers
    # ──────────────────────────────────────────────────────────────────────

    def _strip_fences(self, text: str) -> str:
        """Remove markdown code fences from Gemini output if present."""
        pattern = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
        match = pattern.search(text)
        if match:
            stripped = match.group(1).strip()
            logger.debug("[ORCHESTRATOR] Markdown fences stripped from Gemini response.")
            return stripped
        return text.strip()

    def _build_prompt(self, brief: str, route: str) -> str:
        """
        Construct the route-aware generation prompt for Gemini.

        The route context primes the model as a specialist agent so output
        is tonally and structurally appropriate for the campaign type.
        """
        route_context = (
            f"You are a specialist {route.replace('_', ' ')} creative agent operating "
            f"inside a multi-agent AI orchestration system called Sanaa Nexus. "
            f"Your task is to analyse the creative brief below and produce a structured "
            f"production blueprint in strict JSON format."
        )
        return f"{route_context}\n\n{_SCHEMA_DESCRIPTION}\nCreative Brief:\n{brief}"

    def _call_gemini(self, prompt: str) -> str:
        """
        Submit the prompt to Gemini and return the raw text response.

        Uses response_mime_type='application/json' to enforce JSON-only output
        at the API level, providing a second layer of JSON discipline on top
        of the system prompt instruction.

        Parameters
        ----------
        prompt : The fully constructed route-aware generation prompt.

        Returns
        -------
        str : Raw model output text.

        Raises
        ------
        genai_errors.APIError : On any Gemini API failure.
        RuntimeError          : If the response contains no text candidates.
        """
        if self._client is None:
            raise RuntimeError("Gemini client is not initialised. Check GEMINI_API_KEY.")

        logger.info("[ORCHESTRATOR] Sending prompt to Gemini. model=%s", self.GEMINI_MODEL)

        response = self._client.models.generate_content(
            model=self.GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.4,
            ),
        )

        if not response.text:
            raise RuntimeError(
                "Gemini returned an empty response. "
                "The request may have been blocked by safety filters."
            )

        raw_text = response.text
        logger.info(
            "[ORCHESTRATOR] Gemini response received. length=%d chars", len(raw_text)
        )
        return raw_text

    def _live_process(self, raw_brief: str, route: str) -> dict:
        """
        Full live Route-and-Solve pipeline:
        Prompt construction → Gemini generation (route-aware)
        → fence strip → JSON parse → Pydantic validation → dict.

        Each failure mode returns a structured error dict keyed on 'stage'.
        """
        # Stage 1: Build route-aware prompt
        prompt = self._build_prompt(raw_brief, route)

        # Stage 2: Gemini generation call
        try:
            raw_output = self._call_gemini(prompt)
        except genai_errors.APIError as exc:
            logger.error("[ORCHESTRATOR] Gemini API error — %s", exc)
            return {
                "success": False,
                "error": f"Gemini API error: {exc}",
                "stage": "gemini_generation",
            }
        except RuntimeError as exc:
            logger.error("[ORCHESTRATOR] Gemini runtime error — %s", exc)
            return {
                "success": False,
                "error": str(exc),
                "stage": "gemini_generation",
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ORCHESTRATOR] Gemini call: unhandled exception — %s", exc)
            return {
                "success": False,
                "error": f"Unhandled exception during Gemini call: {exc}",
                "stage": "gemini_generation",
            }

        # Stage 3: Fence stripping and JSON parsing
        clean_output = self._strip_fences(raw_output)
        try:
            parsed = json.loads(clean_output)
        except json.JSONDecodeError as exc:
            logger.error(
                "[ORCHESTRATOR] JSON parse failed. pos=%d raw_snippet='%s...' error=%s",
                exc.pos, clean_output[:200], exc,
            )
            return {
                "success": False,
                "error": (
                    f"Gemini output could not be parsed as JSON: {exc}. "
                    f"This indicates a malformed model response."
                ),
                "raw_output_snippet": clean_output[:500],
                "stage": "json_parse",
            }

        # Stage 4: Pydantic contract validation
        try:
            blueprint = CreativeBlueprint(**parsed)
        except Exception as exc:  # noqa: BLE001
            logger.error("[ORCHESTRATOR] Pydantic validation failed — %s", exc)
            return {
                "success": False,
                "error": (
                    f"Gemini output failed Pydantic contract validation: {exc}. "
                    f"The model response did not conform to the CreativeBlueprint schema."
                ),
                "stage": "pydantic_validation",
            }

        logger.info(
            "[ORCHESTRATOR] Live blueprint validated. route=%s nodes=%d",
            route, len(blueprint.narrative_nodes),
        )
        result = blueprint.model_dump()
        result["route"] = route
        return result

    def _build_mock_blueprint(self) -> CreativeBlueprint:
        """
        Construct a fully-validated, deterministic CreativeBlueprint representing
        a Kenyan Fintech Ad Campaign.  Used in OFFLINE_MOCK_MODE.
        """
        return CreativeBlueprint(
            project_title="Harambee Pay — The Future of Money is Now",
            target_audience=(
                "Kenyan urban professionals aged 22–40, smartphone-first, "
                "active M-Pesa users seeking a seamless, integrated fintech experience"
            ),
            narrative_nodes=[
                # ── Node 1: Brand Origin & Emotional Hook ─────────────────
                NarrativeNode(
                    node_id="node_001",
                    theme="The Struggle Is Real — But So Is the Solution",
                    content=(
                        "Open on a crowded Nairobi matatu at 7 AM. A young professional, "
                        "AMARA (27), juggles her phone, a packed lunch, and a KES 500 note. "
                        "She's trying to pay rent, send money to her mother in Kisumu, and "
                        "buy lunch — all before her 8 AM stand-up. The city moves at full speed "
                        "around her. A notification lights her screen: 'Harambee Pay: Everything "
                        "money, one tap.' She smiles. The chaos doesn't stop — but she's ready for it."
                    ),
                    assets=[
                        AssetRequirement(
                            asset_type="audio_cue",
                            description=(
                                "Nairobi morning ambience bed: matatu horns, hawkers calling, "
                                "distant benga guitar riff at 72 BPM. Fades under VO at :04."
                            ),
                            temporal_marker="0:00–0:08",
                        ),
                        AssetRequirement(
                            asset_type="visual_render",
                            description=(
                                "Handheld tracking shot following Amara through Westlands Bus Stage. "
                                "Golden-hour colour grade. Brand colour (#00A859 green) subtly present "
                                "in clothing and signage. 4K, 24fps, aspect 9:16 for mobile-first cut."
                            ),
                            temporal_marker="0:00–0:10",
                        ),
                        AssetRequirement(
                            asset_type="script_block",
                            description=(
                                "VO (warm, confident female voice): 'Every morning, millions of Kenyans "
                                "carry the weight of money — bills, transfers, payments. "
                                "Harambee Pay was built for exactly this moment.'"
                            ),
                            temporal_marker="0:04–0:12",
                        ),
                    ],
                ),
                # ── Node 2: Product Feature Showcase ──────────────────────
                NarrativeNode(
                    node_id="node_002",
                    theme="One App. Every Transaction. Zero Friction.",
                    content=(
                        "Seamless screen-recording walkthrough of the Harambee Pay app. "
                        "Amara opens the app to a clean dashboard showing her wallet balance, "
                        "linked M-Pesa account, and recent transactions. In three taps she: "
                        "pays her landlord via Paybill, sends KES 2,000 to her mother with a "
                        "personalised voice note, and splits a lunch bill with colleagues using "
                        "the group-pay feature. Each interaction triggers a satisfying haptic "
                        "animation and a Swahili confirmation chime."
                    ),
                    assets=[
                        AssetRequirement(
                            asset_type="ui_element",
                            description=(
                                "Animated dashboard component: balance card with real-time "
                                "balance counter animation (0 → KES 45,230), transaction feed "
                                "with avatar thumbnails, and a persistent bottom nav. "
                                "Design system: Material 3 with brand tokens — primary #00A859."
                            ),
                            temporal_marker="0:12–0:28",
                        ),
                        AssetRequirement(
                            asset_type="visual_render",
                            description=(
                                "Floating phone mockup (Pixel 8 chassis) on a soft green gradient. "
                                "Screen content mirrors live UI element renders. Subtle depth-of-field "
                                "blur on background. Transition: phone dissolves into real-world hands at :28."
                            ),
                            temporal_marker="0:12–0:30",
                        ),
                        AssetRequirement(
                            asset_type="audio_cue",
                            description=(
                                "Interaction sound design: (1) tap confirm — warm 880Hz bell, 80ms decay; "
                                "(2) transfer success — ascending pentatonic 3-note motif in C major; "
                                "(3) group-pay completion — layered clap texture with reverb tail."
                            ),
                            temporal_marker="0:13–0:29",
                        ),
                    ],
                ),
                # ── Node 3: Social Proof & Community Trust ─────────────────
                NarrativeNode(
                    node_id="node_003",
                    theme="Trusted by the Harambee Nation",
                    content=(
                        "A rapid montage of real Kenyan archetypes using Harambee Pay: "
                        "a Kibera tailor accepts payment via QR code; a university student in Eldoret "
                        "pays fees from her hostel room; a Mombasa fisherman receives payment seconds "
                        "after handover; a Nairobi startup founder splits investor lunch expenses. "
                        "Cut to animated social proof ticker: '4.9★ on Play Store · 1.2M active users "
                        "· KES 8B+ processed monthly.' Tagline locks: 'Harambee Pay. Pamoja Tunaweza.'"
                    ),
                    assets=[
                        AssetRequirement(
                            asset_type="audio_cue",
                            description=(
                                "Music track: afrofusion instrumental, 96 BPM, key of F major. "
                                "Builds from sparse guitar + shaker to full ensemble hitting downbeat "
                                "at brand lockup at :44. Licensed or original composition required."
                            ),
                            temporal_marker="0:30–0:48",
                        ),
                        AssetRequirement(
                            asset_type="visual_render",
                            description=(
                                "Colour-graded vignette montage: warm-toned, natural light, authentic "
                                "locations. Transition style: whip-pan with motion-blur frames. "
                                "Social proof ticker rendered as animated lower-third in brand green."
                            ),
                            temporal_marker="0:30–0:46",
                        ),
                        AssetRequirement(
                            asset_type="ui_element",
                            description=(
                                "Animated social proof ticker: horizontal scroll marquee, stat items "
                                "separated by green dot divider. Font: Inter 700, 18sp. "
                                "Stats update via counter animation on entry. WCAG AA contrast >= 4.5:1."
                            ),
                            temporal_marker="0:42–0:48",
                        ),
                    ],
                ),
                # ── Node 4: CTA — Conversion & Download Drive ─────────────
                NarrativeNode(
                    node_id="node_004",
                    theme="Your Money. Your Rules. Download Now.",
                    content=(
                        "Direct CTA sequence. Amara looks directly into camera, holds up her phone "
                        "showing the Harambee Pay home screen. She speaks: 'Nilikuwa nikitumia apps "
                        "tano kwa kazi ya app moja. Harambee Pay inafanya kila kitu.' "
                        "(Subtitled: 'I used to need five apps for one app's job. "
                        "Harambee Pay does it all.') Cut to full-screen brand end-card: logo centred "
                        "on brand green, QR code, Google Play and App Store badges, @HarambeePay."
                    ),
                    assets=[
                        AssetRequirement(
                            asset_type="script_block",
                            description=(
                                "Amara (direct address, Swahili/English subtitled): "
                                "'Nilikuwa nikitumia apps tano kwa kazi ya app moja. "
                                "Harambee Pay inafanya kila kitu.' "
                                "VO tag (English): 'Download Harambee Pay today.' "
                                "Legal super: 'Licensed by the Central Bank of Kenya. T&Cs apply.'"
                            ),
                            temporal_marker="0:48–1:00",
                        ),
                        AssetRequirement(
                            asset_type="visual_render",
                            description=(
                                "Full-bleed brand end-card: Harambee Pay wordmark centred "
                                "(white on #00A859), tagline 'Pamoja Tunaweza' in Inter Light. "
                                "QR code (512×512px, error correction H) for dynamic app store redirect. "
                                "App store badges bottom-anchored. Legal super 10sp white/70% opacity."
                            ),
                            temporal_marker="0:54–1:00",
                        ),
                        AssetRequirement(
                            asset_type="ui_element",
                            description=(
                                "Interactive end-card overlay: tappable QR code expands on hover/tap "
                                "to full-screen store redirect. 'Download Now' CTA button — pill shape, "
                                "#FFFFFF fill, #00A859 label, 56dp height. "
                                "Analytics: fire 'cta_download_tap' event to Firebase on interaction."
                            ),
                            temporal_marker="0:54–1:00",
                        ),
                    ],
                ),
            ],
        )
