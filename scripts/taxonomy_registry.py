#!/usr/bin/env python3
"""OpenDatasets Preparatory Task and Tag Taxonomy Registry.

Maintains a preparatory non-destructive mapping between granular raw task annotations (704 tasks)
and high-level canonical task families (~65-75 families) for future catalog discovery,
together with conservative tag synonym normalization mappings.
Ambiguous domain/application markers or non-standard tasks are explicitly retained in an unresolved
state rather than forced into inaccurate classifications. Raw dataset metadata is strictly preserved.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASETS_DIR = REPO_ROOT / "data" / "datasets"

# ==============================================================================
# Unmapped / Ambiguous Tasks (Preserved without forced classification)
# ==============================================================================

UNMAPPED_OR_UNRESOLVED_TASKS: set[str] = {
    "accessibility",
    "association-rule-mining",
    "biomedical-nlp",
    "civil-engineering",
    "clinical-nlp",
    "decision-support",
    "economic-analysis",
    "educational-nlp",
    "financial-nlp",
    "legal-nlp",
    "pattern-analysis",
    "radar-signal-processing",
}

# ==============================================================================
# Canonical Task Families & Exact Task Mappings
# ==============================================================================

TASK_TO_FAMILY: dict[str, str] = {
    "3d-anomaly-detection": "anomaly-detection",
    "3d-foundation-models": "3d-scene-understanding",
    "3d-human-pose-estimation": "pose-estimation",
    "3d-instance-segmentation": "instance-segmentation",
    "3d-lane-detection": "3d-object-detection",
    "3d-medical-image-segmentation": "medical-image-segmentation",
    "3d-object-classification": "3d-scene-understanding",
    "3d-object-detection": "3d-object-detection",
    "3d-object-generation": "3d-scene-understanding",
    "3d-reconstruction": "3d-reconstruction",
    "3d-scene-reconstruction": "3d-reconstruction",
    "3d-scene-understanding": "3d-scene-understanding",
    "3d-semantic-segmentation": "semantic-segmentation",
    "3d-tracking": "visual-tracking",
    "6d-pose-estimation": "pose-estimation",
    "aboveground-biomass-estimation": "ecological-monitoring",
    "abstract-reasoning": "multimodal-reasoning",
    "abstractive-summarization": "text-summarization",
    "accent-classification": "audio-classification",
    "accuracy-assessment": "benchmark-evaluation",
    "acoustic-analysis": "acoustic-analysis",
    "acoustic-event-detection": "audio-classification",
    "acoustic-event-recognition": "acoustic-analysis",
    "acoustic-modeling": "acoustic-analysis",
    "acoustic-noise-suppression": "speech-enhancement",
    "acoustic-representation-learning": "acoustic-analysis",
    "acoustic-scene-classification": "audio-classification",
    "acoustic-signal-processing": "acoustic-analysis",
    "action-anticipation": "video-understanding",
    "action-classification": "action-recognition",
    "action-detection": "action-recognition",
    "action-recognition": "action-recognition",
    "active-fire-detection": "environmental-monitoring",
    "activity-recognition": "action-recognition",
    "adverse-weather-perception": "autonomous-driving",
    "aerial-image-analysis": "geospatial-analysis",
    "aerodynamic-modeling": "representation-learning",
    "aerosol-assimilation": "earth-climate-modeling",
    "aerosol-forecasting": "earth-climate-modeling",
    "affect-recognition": "biomedical-signal-analysis",
    "age-prediction": "tabular-regression",
    "aging-biomarkers": "clinical-risk-prediction",
    "agricultural-monitoring": "agricultural-monitoring",
    "agricultural-robotics": "embodied-ai",
    "ai-generated-text-detection": "text-classification",
    "air-quality-modeling": "earth-climate-modeling",
    "anemia-detection": "clinical-risk-prediction",
    "anomaly-detection": "anomaly-detection",
    "anomaly-localization": "anomaly-detection",
    "aquatic-ecosystem-health-monitoring": "environmental-monitoring",
    "arrhythmia-detection": "biomedical-signal-analysis",
    "asr": "speech-recognition",
    "assembly-manipulation": "robot-manipulation",
    "atmospheric-chemistry-modeling": "earth-climate-modeling",
    "atmospheric-reanalysis": "earth-climate-modeling",
    "atrial-fibrillation-detection": "biomedical-signal-analysis",
    "audio-captioning": "audio-captioning",
    "audio-classification": "audio-classification",
    "audio-generation": "audio-synthesis",
    "audio-language": "audio-captioning",
    "audio-noise-reduction": "speech-enhancement",
    "audio-quality-assessment": "acoustic-analysis",
    "audio-retrieval": "information-retrieval",
    "audio-signal-processing": "acoustic-analysis",
    "audio-source-separation": "speech-enhancement",
    "audio-tagging": "audio-classification",
    "audio-to-midi-alignment": "music-information-retrieval",
    "audio-visual-diarization": "multimodal-reasoning",
    "audio-visual-speech-separation": "multimodal-reasoning",
    "audiovisual-speech-recognition": "speech-recognition",
    "automated-program-repair": "code-generation",
    "automatic-speech-recognition": "speech-recognition",
    "automl-benchmarking": "benchmark-evaluation",
    "autonomic-assessment": "clinical-risk-prediction",
    "autonomous-driving": "autonomous-driving",
    "avian-distribution-modeling": "ecological-monitoring",
    "behavior-analysis": "embodied-ai",
    "behavior-cloning": "embodied-ai",
    "benchmark": "benchmark-evaluation",
    "bimanual-manipulation": "robot-manipulation",
    "binary-classification": "tabular-classification",
    "binding-affinity-prediction": "molecular-modeling",
    "bioacoustic-monitoring": "audio-classification",
    "bioacoustics": "audio-classification",
    "biodiversity-monitoring": "ecological-monitoring",
    "bioinformatics": "genomics-bioinformatics",
    "biomass-burning-accounting": "environmental-monitoring",
    "biomedical-signal-processing": "biomedical-signal-analysis",
    "biometric-identification": "biomedical-signal-analysis",
    "blind-source-separation": "biomedical-signal-analysis",
    "boundary-detection": "instance-segmentation",
    "bounding-box-localization": "object-detection",
    "brain-computer-interface": "biomedical-signal-analysis",
    "building-damage-classification": "visual-inspection",
    "building-detection": "geospatial-analysis",
    "building-footprint-extraction": "geospatial-analysis",
    "burned-area-mapping": "environmental-monitoring",
    "carbon-emissions-estimation": "earth-climate-modeling",
    "carbon-stock-quantification": "earth-climate-modeling",
    "cardiac-mri-segmentation": "medical-image-segmentation",
    "causal-reasoning": "multimodal-reasoning",
    "cell-classification": "medical-image-analysis",
    "cell-segmentation": "medical-image-segmentation",
    "change-detection": "geospatial-analysis",
    "character-recognition": "optical-character-recognition",
    "chart-reasoning": "document-understanding",
    "chart-understanding": "document-understanding",
    "chest-xray-classification": "medical-image-analysis",
    "chinese-ocr": "optical-character-recognition",
    "churn-prediction": "tabular-classification",
    "claim-verification": "natural-language-inference",
    "classification": "tabular-classification",
    "climate-anomaly-detection": "earth-climate-modeling",
    "climate-change-trend-analysis": "earth-climate-modeling",
    "climate-modeling": "earth-climate-modeling",
    "climate-monitoring": "earth-climate-modeling",
    "climate-trend-analysis": "earth-climate-modeling",
    "climate-trend-estimation": "earth-climate-modeling",
    "climate-zone-classification": "earth-climate-modeling",
    "climatological-spatial-interpolation": "earth-climate-modeling",
    "clinical-reasoning": "clinical-risk-prediction",
    "clinical-risk-prediction": "clinical-risk-prediction",
    "clinical-risk-scoring": "clinical-risk-prediction",
    "clustering": "tabular-classification",
    "code-generation": "code-generation",
    "code-repair": "code-generation",
    "code-summarization": "text-summarization",
    "commonsense-reasoning": "multimodal-reasoning",
    "composed-image-retrieval": "image-text-retrieval",
    "compositional-reasoning": "multimodal-reasoning",
    "compressed-sensing": "representation-learning",
    "contact-prediction": "robot-manipulation",
    "contact-rich-manipulation": "robot-manipulation",
    "contaminant-concentration-modeling": "environmental-monitoring",
    "continuous-control": "embodied-ai",
    "contour-detection": "instance-segmentation",
    "conversation": "dialogue-systems",
    "conversational-ai": "dialogue-systems",
    "conversational-qa": "question-answering",
    "cooperative-perception": "autonomous-driving",
    "cooperative-tracking": "visual-tracking",
    "coral-bleaching-risk-prediction": "environmental-monitoring",
    "coreference-resolution": "coreference-resolution",
    "counterfeit-detection": "visual-inspection",
    "credit-risk-assessment": "anomaly-detection",
    "critical-care-monitoring": "clinical-risk-prediction",
    "crop-mapping": "agricultural-monitoring",
    "crop-phenology-tracking": "agricultural-monitoring",
    "crop-type-classification": "agricultural-monitoring",
    "crop-weed-segmentation": "semantic-segmentation",
    "crop-yield-prediction": "agricultural-monitoring",
    "cross-embodiment-control": "embodied-ai",
    "cross-environment-generalization": "representation-learning",
    "cross-lingual-transfer": "machine-translation",
    "cross-modal-retrieval": "image-text-retrieval",
    "cross-page-reasoning": "document-understanding",
    "crowd-counting": "object-detection",
    "ct-segmentation": "medical-image-segmentation",
    "currency-recognition": "optical-character-recognition",
    "curved-text-detection": "optical-character-recognition",
    "customer-segmentation": "tabular-classification",
    "data-augmentation": "representation-learning",
    "data-extraction": "document-understanding",
    "data-generation": "representation-learning",
    "data-to-text": "language-modeling",
    "defect-detection": "visual-inspection",
    "defect-segmentation": "semantic-segmentation",
    "demand-forecasting": "time-series-forecasting",
    "depth-estimation": "depth-estimation",
    "descriptor-evaluation": "benchmark-evaluation",
    "dexterous-grasping": "robot-manipulation",
    "diabetic-retinopathy-grading": "medical-image-analysis",
    "diagram-understanding": "document-understanding",
    "dialect-identification": "text-classification",
    "dialog": "dialogue-systems",
    "dialogue-act-classification": "dialogue-systems",
    "dialogue-reasoning": "multimodal-reasoning",
    "dialogue-state-tracking": "dialogue-systems",
    "dialogue-summarization": "text-summarization",
    "dialogue-understanding": "dialogue-systems",
    "digit-recognition": "optical-character-recognition",
    "dimensionality-reduction": "representation-learning",
    "disaster-damage-assessment": "environmental-monitoring",
    "discourse-analysis": "linguistic-analysis",
    "discrete-reasoning": "multimodal-reasoning",
    "disease-detection": "medical-image-analysis",
    "disease-diagnosis": "medical-image-analysis",
    "disparity-estimation": "depth-estimation",
    "document-classification": "document-understanding",
    "document-layout-analysis": "document-understanding",
    "document-parsing": "document-understanding",
    "document-retrieval": "document-understanding",
    "document-summarization": "document-understanding",
    "document-understanding": "document-understanding",
    "document-visual-question-answering": "visual-question-answering",
    "domain-adaptation": "representation-learning",
    "domain-generalization": "representation-learning",
    "domestic-manipulation": "robot-manipulation",
    "driving-behavior-modeling": "autonomous-driving",
    "drone-surveillance": "geospatial-analysis",
    "drought-early-warning": "earth-climate-modeling",
    "drought-impact-assessment": "earth-climate-modeling",
    "dual-arm-manipulation": "robot-manipulation",
    "ecg-classification": "biomedical-signal-analysis",
    "ecg-denoising": "biomedical-signal-analysis",
    "ecological-forecasting": "ecological-monitoring",
    "ecological-niche-modeling": "ecological-monitoring",
    "ecological-range-estimation": "ecological-monitoring",
    "ecosystem-flux-modeling": "ecological-monitoring",
    "edge-detection": "instance-segmentation",
    "eeg-analysis": "biomedical-signal-analysis",
    "egocentric-vision": "video-understanding",
    "embodied-ai": "embodied-ai",
    "embodied-navigation": "embodied-ai",
    "emotion-classification": "text-classification",
    "emotion-recognition": "multimodal-reasoning",
    "emotional-speech-synthesis": "audio-synthesis",
    "end-to-end-driving": "autonomous-driving",
    "energy-prediction": "tabular-regression",
    "engineering-prediction": "tabular-regression",
    "ensemble-temperature-reconstruction": "earth-climate-modeling",
    "entity-linking": "named-entity-recognition",
    "environmental-modeling": "earth-climate-modeling",
    "environmental-sensor-telemetry-analysis": "environmental-monitoring",
    "environmental-sound-classification": "audio-classification",
    "evaluation-benchmark": "benchmark-evaluation",
    "event-camera-perception": "video-understanding",
    "event-inference": "video-understanding",
    "everyday-manipulation": "robot-manipulation",
    "evidence-retrieval": "information-retrieval",
    "extreme-weather-monitoring": "earth-climate-modeling",
    "face-alignment": "pose-estimation",
    "face-detection": "object-detection",
    "face-recognition": "image-classification",
    "face-verification": "image-classification",
    "facial-landmark-detection": "object-detection",
    "fact-checking": "natural-language-inference",
    "fact-verification": "natural-language-inference",
    "failure-reflection": "embodied-ai",
    "feature-matching": "representation-learning",
    "fetal-ecg-extraction": "biomedical-signal-analysis",
    "fetal-hypoxia-detection": "biomedical-signal-analysis",
    "few-shot-learning": "representation-learning",
    "field-boundary-detection": "agricultural-monitoring",
    "fill-mask": "language-modeling",
    "fine-grained-classification": "image-classification",
    "fine-grained-image-classification": "image-classification",
    "fire-emissions-quantification": "earth-climate-modeling",
    "flood-and-drought-analysis": "earth-climate-modeling",
    "flood-detection": "geospatial-analysis",
    "flood-forecasting": "environmental-monitoring",
    "forecasting": "time-series-forecasting",
    "forensic-analysis": "anomaly-detection",
    "forest-canopy-structure-analysis": "ecological-monitoring",
    "form-understanding": "document-understanding",
    "foundation-model-pretraining": "representation-learning",
    "fruit-detection": "agricultural-monitoring",
    "gap-acceptance-modeling": "autonomous-driving",
    "general-language-understanding": "benchmark-evaluation",
    "geohazard-assessment": "environmental-monitoring",
    "geospatial-analysis": "geospatial-analysis",
    "global-warming-monitoring": "earth-climate-modeling",
    "graph-classification": "graph-learning",
    "graph-machine-learning": "graph-learning",
    "graph-regression": "graph-learning",
    "graph-representation-learning": "graph-learning",
    "grasp-pose-detection": "pose-estimation",
    "greenhouse-gas-monitoring": "earth-climate-modeling",
    "grounded-captioning": "image-text-retrieval",
    "grounded-qa": "question-answering",
    "hand-object-interaction": "action-recognition",
    "hand-pose-estimation": "pose-estimation",
    "handwriting-recognition": "optical-character-recognition",
    "handwritten-character-recognition": "optical-character-recognition",
    "hate-speech-detection": "text-classification",
    "hd-map-updating": "autonomous-driving",
    "head-pose-estimation": "pose-estimation",
    "healthcare-diagnostics": "clinical-risk-prediction",
    "heart-failure-detection": "clinical-risk-prediction",
    "heart-rate-estimation": "biomedical-signal-analysis",
    "heart-rate-variability": "biomedical-signal-analysis",
    "heartbeat-detection": "biomedical-signal-analysis",
    "hemodynamic-monitoring": "clinical-risk-prediction",
    "heterogeneous-graph-learning": "graph-learning",
    "hierarchical-classification": "tabular-classification",
    "hierarchical-forecasting": "time-series-forecasting",
    "hierarchical-policy-learning": "embodied-ai",
    "household-robotics": "embodied-ai",
    "human-activity-recognition": "action-recognition",
    "human-tracking": "visual-tracking",
    "hydrological-modeling": "hydrological-modeling",
    "hydrological-monitoring": "hydrological-modeling",
    "hydrological-routing": "hydrological-modeling",
    "hypotension-prediction": "clinical-risk-prediction",
    "image-alignment": "representation-learning",
    "image-captioning": "image-text-retrieval",
    "image-classification": "image-classification",
    "image-generation": "image-generation-enhancement",
    "image-matching": "representation-learning",
    "image-reconstruction": "image-generation-enhancement",
    "image-search": "information-retrieval",
    "image-segmentation": "semantic-segmentation",
    "image-text-alignment": "image-text-retrieval",
    "image-text-matching": "image-text-retrieval",
    "image-to-image-translation": "image-generation-enhancement",
    "imbalanced-classification": "tabular-classification",
    "imitation-learning": "embodied-ai",
    "in-the-wild-manipulation": "robot-manipulation",
    "information-extraction": "named-entity-recognition",
    "information-retrieval": "information-retrieval",
    "instance-segmentation": "instance-segmentation",
    "instruction-tuning": "language-modeling",
    "instrument-recognition": "audio-classification",
    "intent-classification": "text-classification",
    "intent-prediction": "text-classification",
    "interactive-behavior-prediction": "embodied-ai",
    "intrusion-detection": "cybersecurity-analysis",
    "inverse-dynamics-modeling": "embodied-ai",
    "iot-security": "cybersecurity-analysis",
    "irrigation-detection": "agricultural-monitoring",
    "key-information-extraction": "named-entity-recognition",
    "keypoint-detection": "pose-estimation",
    "keyword-spotting": "audio-classification",
    "knowledge-based-vqa": "visual-question-answering",
    "knowledge-graph-completion": "graph-learning",
    "knowledge-transfer": "representation-learning",
    "land-cover-classification": "geospatial-analysis",
    "land-cover-mapping": "geospatial-analysis",
    "land-surface-forecasting": "time-series-forecasting",
    "land-use-classification": "geospatial-analysis",
    "landmark-detection": "object-detection",
    "landslide-detection": "geospatial-analysis",
    "lane-change-prediction": "autonomous-driving",
    "lane-detection": "autonomous-driving",
    "language-conditioned-control": "embodied-ai",
    "language-conditioned-manipulation": "robot-manipulation",
    "language-identification": "text-classification",
    "language-modeling": "language-modeling",
    "language-modeling-evaluation": "language-modeling",
    "language-understanding": "language-modeling",
    "large-scale-simulation": "representation-learning",
    "lesion-detection": "medical-image-analysis",
    "lesion-segmentation": "medical-image-segmentation",
    "lidar-odometry": "slam-and-odometry",
    "lidar-segmentation": "semantic-segmentation",
    "lifelong-learning": "representation-learning",
    "lifelong-localization": "slam-and-odometry",
    "line-item-recognition": "document-understanding",
    "link-prediction": "graph-learning",
    "lip-reading": "speech-recognition",
    "long-horizon-manipulation": "robot-manipulation",
    "long-tail-recognition": "image-classification",
    "long-term-localization": "slam-and-odometry",
    "long-term-slam": "slam-and-odometry",
    "long-term-trend-analysis": "time-series-forecasting",
    "loop-closure-detection": "slam-and-odometry",
    "machine-reading-comprehension": "question-answering",
    "machine-translation": "machine-translation",
    "malware-detection": "cybersecurity-analysis",
    "map-change-detection": "geospatial-analysis",
    "marine-heatwave-detection": "environmental-monitoring",
    "materials-property-prediction": "tabular-regression",
    "mathematical-reasoning": "mathematical-reasoning",
    "medical-image-analysis": "medical-image-analysis",
    "medical-image-segmentation": "medical-image-segmentation",
    "medical-imaging": "medical-image-analysis",
    "medical-object-detection": "medical-image-analysis",
    "medical-visual-question-answering": "visual-question-answering",
    "melanoma-detection": "medical-image-analysis",
    "melody-extraction": "music-information-retrieval",
    "meteorological-forecasting": "time-series-forecasting",
    "metric-localization": "slam-and-odometry",
    "migration-timing-prediction": "ecological-monitoring",
    "mobile-manipulation": "robot-manipulation",
    "molecular-property-prediction": "molecular-modeling",
    "molecular-simulation": "molecular-modeling",
    "monocular-depth-estimation": "depth-estimation",
    "mortality-prediction": "clinical-risk-prediction",
    "motion-estimation": "visual-tracking",
    "motion-forecasting": "motion-planning",
    "motion-planning": "motion-planning",
    "motor-imagery-classification": "biomedical-signal-analysis",
    "mri-reconstruction": "medical-image-analysis",
    "multi-agent-behavior-prediction": "embodied-ai",
    "multi-choice-qa": "question-answering",
    "multi-class-classification": "tabular-classification",
    "multi-embodiment-learning": "embodied-ai",
    "multi-hop-reasoning": "multimodal-reasoning",
    "multi-label-classification": "tabular-classification",
    "multi-object-tracking": "visual-tracking",
    "multi-output-regression": "tabular-regression",
    "multi-page-reasoning": "document-understanding",
    "multi-robot-learning": "embodied-ai",
    "multi-task-evaluation": "benchmark-evaluation",
    "multi-view-perception": "3d-scene-understanding",
    "multichannel-speech-enhancement": "speech-enhancement",
    "multiclass-classification": "tabular-classification",
    "multilingual-evaluation": "benchmark-evaluation",
    "multimodal-classification": "multimodal-reasoning",
    "multimodal-evaluation": "multimodal-reasoning",
    "multimodal-fusion": "multimodal-reasoning",
    "multimodal-learning": "multimodal-reasoning",
    "multimodal-perception": "multimodal-reasoning",
    "multimodal-reasoning": "multimodal-reasoning",
    "multiple-choice": "question-answering",
    "multiple-choice-qa": "question-answering",
    "multiple-object-tracking": "visual-tracking",
    "multispectral-detection": "object-detection",
    "music-genre-classification": "music-information-retrieval",
    "music-information-retrieval": "music-information-retrieval",
    "music-source-separation": "speech-enhancement",
    "music-transcription": "music-information-retrieval",
    "myocardial-infarction-detection": "biomedical-signal-analysis",
    "myocardial-ischemia-detection": "biomedical-signal-analysis",
    "named-entity-recognition": "named-entity-recognition",
    "natural-language-generation": "text-generation",
    "natural-language-inference": "natural-language-inference",
    "natural-language-processing": "language-modeling",
    "natural-language-understanding": "language-modeling",
    "near-real-time-hazard-monitoring": "environmental-monitoring",
    "network-intrusion-detection": "cybersecurity-analysis",
    "neural-audio-synthesis": "audio-synthesis",
    "next-word-prediction": "language-modeling",
    "node-classification": "graph-learning",
    "nodule-detection": "medical-image-analysis",
    "noise-robust-asr": "speech-recognition",
    "noise-robustness-evaluation": "benchmark-evaluation",
    "noise-suppression": "speech-enhancement",
    "novel-view-synthesis": "3d-reconstruction",
    "object-detection": "object-detection",
    "object-grounding": "visual-grounding",
    "object-pose-estimation": "pose-estimation",
    "object-recognition": "object-detection",
    "occupancy-detection": "environmental-monitoring",
    "ocean-heat-content-estimation": "earth-climate-modeling",
    "oceanic-circulation-modeling": "earth-climate-modeling",
    "ocr": "optical-character-recognition",
    "odometry": "slam-and-odometry",
    "offensive-language-identification": "content-moderation",
    "offline-imitation-learning": "embodied-ai",
    "one-shot-learning": "representation-learning",
    "optical-character-recognition": "optical-character-recognition",
    "optical-flow": "visual-tracking",
    "optical-flow-estimation": "visual-tracking",
    "organ-level-segmentation": "medical-image-segmentation",
    "oriented-bounding-box-detection": "object-detection",
    "out-of-distribution-detection": "representation-learning",
    "overhead-object-detection": "geospatial-analysis",
    "panoptic-segmentation": "instance-segmentation",
    "paraphrase-identification": "language-modeling",
    "particle-identification": "molecular-modeling",
    "pathological-voice-detection": "acoustic-analysis",
    "pattern-recognition": "tabular-classification",
    "pedestrian-detection": "object-detection",
    "perioperative-risk-prediction": "clinical-risk-prediction",
    "phoneme-recognition": "acoustic-analysis",
    "phonetic-analysis": "acoustic-analysis",
    "phrase-grounding": "image-text-retrieval",
    "pitch-detection": "music-information-retrieval",
    "pixel-labeling": "semantic-segmentation",
    "place-recognition": "slam-and-odometry",
    "plant-classification": "agricultural-monitoring",
    "plant-disease-detection": "agricultural-monitoring",
    "plant-identification": "ecological-monitoring",
    "plant-pathology": "agricultural-monitoring",
    "plant-phenotyping": "agricultural-monitoring",
    "play-data": "robot-manipulation",
    "point-cloud-classification": "3d-scene-understanding",
    "point-cloud-pretraining": "representation-learning",
    "point-cloud-registration": "3d-reconstruction",
    "point-cloud-segmentation": "semantic-segmentation",
    "pointgoal-navigation": "embodied-ai",
    "polyp-segmentation": "medical-image-segmentation",
    "polysomnography-analysis": "biomedical-signal-analysis",
    "population-trend-estimation": "ecological-monitoring",
    "pose-estimation": "pose-estimation",
    "ppg-quality-assessment": "biomedical-signal-analysis",
    "pre-training": "representation-learning",
    "precipitation-estimation": "earth-climate-modeling",
    "precision-livestock-farming": "agricultural-monitoring",
    "predictive-maintenance": "anomaly-detection",
    "pretraining": "representation-learning",
    "program-synthesis": "code-generation",
    "protein-protein-interaction": "genomics-bioinformatics",
    "protein-structure-prediction": "genomics-bioinformatics",
    "quality-classification": "biomedical-signal-analysis",
    "quantum-chemistry": "molecular-modeling",
    "question-answering": "question-answering",
    "question-decomposition": "question-answering",
    "radar-perception": "autonomous-driving",
    "radar-slam": "slam-and-odometry",
    "rainfall-monitoring": "earth-climate-modeling",
    "ramp-merging-modeling": "autonomous-driving",
    "reading-comprehension": "question-answering",
    "reading-order-extraction": "document-understanding",
    "reasoning": "multimodal-reasoning",
    "receipt-understanding": "document-understanding",
    "referring-expression-comprehension": "visual-grounding",
    "regression": "tabular-regression",
    "reinforcement-learning": "embodied-ai",
    "relation-extraction": "named-entity-recognition",
    "relational-reasoning": "multimodal-reasoning",
    "remaining-useful-life-prediction": "anomaly-detection",
    "remote-sensing": "geospatial-analysis",
    "report-generation": "text-generation",
    "representation-learning": "representation-learning",
    "response-selection": "dialogue-systems",
    "rgb-d-segmentation": "depth-estimation",
    "risk-assessment": "anomaly-detection",
    "river-network-modeling": "hydrological-modeling",
    "river-runoff-forecasting": "hydrological-modeling",
    "road-condition-classification": "autonomous-driving",
    "road-extraction": "geospatial-analysis",
    "road-network-extraction": "geospatial-analysis",
    "road-scene-understanding": "autonomous-driving",
    "road-topology-reasoning": "autonomous-driving",
    "robot-localization": "slam-and-odometry",
    "robot-manipulation": "robot-manipulation",
    "robotic-grasping": "robot-manipulation",
    "robustness-benchmark": "benchmark-evaluation",
    "rule-induction": "mathematical-reasoning",
    "safety-surrogate-analysis": "autonomous-driving",
    "salient-object-detection": "semantic-segmentation",
    "salinity-profile-forecasting": "time-series-forecasting",
    "sar-optical-fusion": "geospatial-analysis",
    "satellite-imagery-analysis": "geospatial-analysis",
    "scene-classification": "image-classification",
    "scene-completion": "3d-scene-understanding",
    "scene-flow-estimation": "visual-tracking",
    "scene-graph-generation": "multimodal-reasoning",
    "scene-parsing": "semantic-segmentation",
    "scene-recognition": "image-classification",
    "scene-text-detection": "optical-character-recognition",
    "scene-text-localization": "optical-character-recognition",
    "scene-text-recognition": "optical-character-recognition",
    "scene-understanding": "3d-scene-understanding",
    "scientific-machine-learning": "representation-learning",
    "scientific-reasoning": "multimodal-reasoning",
    "seismocardiography": "biomedical-signal-analysis",
    "self-supervised-learning": "representation-learning",
    "semantic-entity-recognition": "named-entity-recognition",
    "semantic-parsing": "linguistic-analysis",
    "semantic-search": "information-retrieval",
    "semantic-segmentation": "semantic-segmentation",
    "semantic-similarity": "linguistic-analysis",
    "semi-supervised-learning": "representation-learning",
    "sensor-classification": "action-recognition",
    "sensor-fusion": "representation-learning",
    "sensor-map-fusion": "representation-learning",
    "sentence-fusion": "language-modeling",
    "sentiment-analysis": "text-classification",
    "shape-retrieval": "information-retrieval",
    "sign-language-processing": "action-recognition",
    "signal-classification": "biomedical-signal-analysis",
    "signal-denoising": "biomedical-signal-analysis",
    "signal-processing": "acoustic-analysis",
    "signal-quality-assessment": "biomedical-signal-analysis",
    "single-object-tracking": "visual-tracking",
    "skin-disease-classification": "medical-image-analysis",
    "sleep-apnea-detection": "biomedical-signal-analysis",
    "sleep-staging": "biomedical-signal-analysis",
    "slot-filling": "named-entity-recognition",
    "software-engineering-agents": "code-generation",
    "soil-property-prediction": "agricultural-monitoring",
    "sound-event-detection": "audio-classification",
    "sound-separation": "acoustic-analysis",
    "source-separation": "speech-enhancement",
    "spam-detection": "text-classification",
    "span-extraction": "named-entity-recognition",
    "spatial-temperature-homogenization": "earth-climate-modeling",
    "spatial-temporal-forecasting": "time-series-forecasting",
    "spatio-temporal-action-localization": "action-recognition",
    "spatiotemporal-forecasting": "time-series-forecasting",
    "speaker-diarization": "speaker-recognition",
    "speaker-identification": "speaker-recognition",
    "speaker-verification": "speaker-recognition",
    "species-distribution-modeling": "ecological-monitoring",
    "species-identification": "ecological-monitoring",
    "spectroscopy-analysis": "molecular-modeling",
    "speech-emotion-recognition": "audio-classification",
    "speech-enhancement": "speech-enhancement",
    "speech-processing": "acoustic-analysis",
    "speech-recognition": "speech-recognition",
    "speech-separation": "speech-enhancement",
    "speech-synthesis": "audio-synthesis",
    "speech-translation": "speech-translation",
    "spoken-language-understanding": "language-modeling",
    "sports-analytics": "video-understanding",
    "stereo-depth-estimation": "depth-estimation",
    "stereo-matching": "depth-estimation",
    "streamflow-modeling": "hydrological-modeling",
    "stress-detection": "biomedical-signal-analysis",
    "style-classification": "text-classification",
    "suboptimal-data-learning": "embodied-ai",
    "summarization": "text-summarization",
    "surface-reconstruction": "3d-reconstruction",
    "surface-temperature-analysis": "earth-climate-modeling",
    "surface-temperature-monitoring": "earth-climate-modeling",
    "surface-temperature-reconstruction": "earth-climate-modeling",
    "surface-water-mapping": "hydrological-modeling",
    "symbolic-music-modeling": "music-information-retrieval",
    "table-detection": "document-understanding",
    "table-question-answering": "question-answering",
    "table-reasoning": "document-understanding",
    "table-recognition": "document-understanding",
    "table-structure-recognition": "document-understanding",
    "tabular-classification": "tabular-classification",
    "tabular-regression": "tabular-regression",
    "task-oriented-dialogue": "dialogue-systems",
    "temperature-anomaly-estimation": "earth-climate-modeling",
    "temporal-reasoning": "multimodal-reasoning",
    "tense-classification": "text-classification",
    "terrestrial-reanalysis": "earth-climate-modeling",
    "test-output-prediction": "code-generation",
    "text-classification": "text-classification",
    "text-detection": "optical-character-recognition",
    "text-generation": "text-generation",
    "text-ranking": "information-retrieval",
    "text-recognition": "optical-character-recognition",
    "text-to-speech": "audio-synthesis",
    "text-to-sql": "code-generation",
    "thermal-anomaly-tracking": "environmental-monitoring",
    "thermal-imaging": "visual-inspection",
    "thermal-sensing": "visual-inspection",
    "thermal-stress-monitoring": "earth-climate-modeling",
    "time-series-analysis": "time-series-forecasting",
    "time-series-anomaly-detection": "time-series-forecasting",
    "time-series-classification": "time-series-forecasting",
    "time-series-forecasting": "time-series-forecasting",
    "token-classification": "named-entity-recognition",
    "topic-classification": "text-classification",
    "tracking": "visual-tracking",
    "traffic-forecasting": "autonomous-driving",
    "trajectory-optimization": "embodied-ai",
    "trajectory-prediction": "motion-planning",
    "trajectory-synthesis": "embodied-ai",
    "transfer-learning": "representation-learning",
    "transliteration": "language-modeling",
    "traversability-estimation": "autonomous-driving",
    "treatment-recommendation": "agricultural-monitoring",
    "tumor-segmentation": "medical-image-segmentation",
    "uav-remote-sensing": "geospatial-analysis",
    "unsupervised-learning": "representation-learning",
    "unsupervised-representation-learning": "representation-learning",
    "urban-growth-monitoring": "geospatial-analysis",
    "urban-scene-understanding": "autonomous-driving",
    "urban-sound-tagging": "audio-classification",
    "vegetation-health-monitoring": "agricultural-monitoring",
    "vessel-segmentation": "medical-image-segmentation",
    "video-classification": "video-understanding",
    "video-object-segmentation": "semantic-segmentation",
    "video-question-answering": "video-understanding",
    "video-reasoning": "video-understanding",
    "video-tracking": "visual-tracking",
    "video-understanding": "video-understanding",
    "vision-language-action": "image-text-retrieval",
    "vision-language-compositionality": "image-text-retrieval",
    "vision-language-understanding": "image-text-retrieval",
    "visual-affordance-grounding": "embodied-ai",
    "visual-commonsense-reasoning": "multimodal-reasoning",
    "visual-counting": "object-detection",
    "visual-dialog": "dialogue-systems",
    "visual-entailment": "natural-language-inference",
    "visual-grounding": "visual-grounding",
    "visual-odometry": "slam-and-odometry",
    "visual-prediction": "video-understanding",
    "visual-question-answering": "visual-question-answering",
    "visual-reasoning": "multimodal-reasoning",
    "visual-representation-learning": "representation-learning",
    "visual-slam": "slam-and-odometry",
    "visual-spatial-reasoning": "multimodal-reasoning",
    "visual-speech-recognition": "speech-recognition",
    "visual-tracking": "visual-tracking",
    "voice-conversion": "audio-synthesis",
    "vqa": "visual-question-answering",
    "vulnerable-road-user-prediction": "autonomous-driving",
    "water-occurrence-trend-analysis": "hydrological-modeling",
    "water-quality-assessment": "environmental-monitoring",
    "watershed-delineation": "hydrological-modeling",
    "waveform-segmentation": "biomedical-signal-analysis",
    "weakly-supervised-learning": "representation-learning",
    "weakly-supervised-localization": "object-detection",
    "weather-forecasting": "earth-climate-modeling",
    "weed-detection": "agricultural-monitoring",
    "whole-body-control": "embodied-ai",
    "wildfire-damage-assessment": "environmental-monitoring",
    "word-recognition": "optical-character-recognition",
    "writer-identification": "optical-character-recognition",
    "yield-estimation": "agricultural-monitoring",
    "yield-prediction": "agricultural-monitoring",
    "zero-shot-audio-classification": "audio-classification",
    "zero-shot-cross-lingual-transfer": "machine-translation",
}

# Computed dynamically from TASK_TO_FAMILY for consistency
FAMILY_TO_TASKS: dict[str, list[str]] = defaultdict(list)
for _t, _f in sorted(TASK_TO_FAMILY.items()):
    FAMILY_TO_TASKS[_f].append(_t)
FAMILY_TO_TASKS = dict(sorted(FAMILY_TO_TASKS.items()))

# ==============================================================================
# Tag Synonym Normalization Mappings
# ==============================================================================

TAG_SYNONYMS: dict[str, str] = {
    "acoustics": "acoustic",
    "aerosols": "aerosol",
    "audio-dataset": "audio",
    "banknotes": "banknote",
    "benchmarks": "benchmark",
    "bengali": "bangla",
    "building-footprints": "building-footprint",
    "cv": "computer-vision",
    "eval": "evaluation",
    "evaluation-benchmark": "benchmark",
    "evaluation-benchmarks": "benchmark",
    "evaluations": "evaluation",
    "hd-maps": "hd-map",
    "image-dataset": "vision",
    "multimodal-dataset": "multimodal",
    "nlp-dataset": "nlp",
    "pets": "pet",
    "point-clouds": "point-cloud",
    "relational-databases": "relational-database",
    "sensors": "sensor",
}


# ==============================================================================
# Helper Functions
# ==============================================================================

def get_canonical_task_family(task: str) -> str:
    """Resolve a raw task annotation to its canonical task family.

    Returns the canonical family identifier for mapped tasks, "unresolved"
    for ambiguous domain/application context tags, or "other" for
    completely unrecognized tasks.
    """
    if not task or not isinstance(task, str):
        return "other"
    clean_task = task.strip().lower()
    if clean_task in UNMAPPED_OR_UNRESOLVED_TASKS:
        return "unresolved"
    if clean_task in TASK_TO_FAMILY:
        return TASK_TO_FAMILY[clean_task]

    # Fallback heuristic: clean punctuation
    slug_task = re.sub(r"[^a-z0-9]+", "-", clean_task).strip("-")
    if slug_task in UNMAPPED_OR_UNRESOLVED_TASKS:
        return "unresolved"
    if slug_task in TASK_TO_FAMILY:
        return TASK_TO_FAMILY[slug_task]
    return "other"


def get_dataset_canonical_tasks(dataset_or_tasks: dict[str, Any] | list[str]) -> list[str]:
    """Extract unique, ordered canonical task families for a dataset or task list.

    Omits unresolved or unrecognized tasks to preserve pure canonical discovery.
    """
    if isinstance(dataset_or_tasks, dict):
        raw_tasks = dataset_or_tasks.get("tasks", [])
    elif isinstance(dataset_or_tasks, list):
        raw_tasks = dataset_or_tasks
    else:
        return []

    families: list[str] = []
    seen: set[str] = set()
    for t in raw_tasks:
        if isinstance(t, str):
            fam = get_canonical_task_family(t)
            if fam and fam not in seen and fam not in ("other", "unresolved"):
                seen.add(fam)
                families.append(fam)
    return families


def normalize_tag(tag: str) -> str:
    """Return the canonical normalized representation for a tag string."""
    if not tag or not isinstance(tag, str):
        return ""
    clean = tag.strip().lower()
    return TAG_SYNONYMS.get(clean, clean)


def normalize_dataset_tags(tags: list[str]) -> list[str]:
    """Return unique, ordered normalized tags for a tag list."""
    normalized: list[str] = []
    seen: set[str] = set()
    for t in tags:
        if isinstance(t, str):
            norm = normalize_tag(t)
            if norm and norm not in seen:
                seen.add(norm)
                normalized.append(norm)
    return normalized


def audit_catalog_taxonomy(datasets_dir: Path | None = None) -> dict[str, Any]:
    """Audit task and tag distributions across the catalog without modifying files."""
    data_dir = datasets_dir or DEFAULT_DATASETS_DIR
    all_tasks: set[str] = set()
    all_tags: set[str] = set()
    task_counts: dict[str, int] = defaultdict(int)
    family_counts: dict[str, int] = defaultdict(int)
    tag_counts: dict[str, int] = defaultdict(int)
    total_datasets = 0

    for fpath in sorted(data_dir.glob("*.json")):
        with open(fpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        total_datasets += 1
        d_tasks = data.get("tasks", [])
        d_tags = data.get("tags", [])

        for t in d_tasks:
            all_tasks.add(t)
            task_counts[t] += 1

        for fam in get_dataset_canonical_tasks(d_tasks):
            family_counts[fam] += 1

        for tg in d_tags:
            all_tags.add(tg)
            tag_counts[tg] += 1

    covered_tasks = sum(1 for t in all_tasks if t in TASK_TO_FAMILY)
    unresolved_tasks = sum(1 for t in all_tasks if t in UNMAPPED_OR_UNRESOLVED_TASKS)
    return {
        "total_datasets": total_datasets,
        "unique_raw_tasks": len(all_tasks),
        "covered_raw_tasks": covered_tasks,
        "unresolved_raw_tasks": unresolved_tasks,
        "task_coverage_ratio": covered_tasks / len(all_tasks) if all_tasks else 1.0,
        "canonical_families_count": len(FAMILY_TO_TASKS),
        "active_canonical_families": len(family_counts),
        "unique_raw_tags": len(all_tags),
        "normalized_synonyms_count": len(TAG_SYNONYMS),
        "family_distribution": dict(sorted(family_counts.items(), key=lambda x: x[1], reverse=True)),
    }


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDatasets Taxonomy Registry")
    parser.add_argument("--audit", action="store_true", help="Audit catalog taxonomy coverage")
    parser.add_argument("--datasets-dir", type=Path, default=DEFAULT_DATASETS_DIR)
    parser.add_argument("--json", action="store_true", help="Output audit report as JSON")
    parsed = parser.parse_args(args)

    report = audit_catalog_taxonomy(parsed.datasets_dir)
    if parsed.json:
        print(json.dumps(report, indent=2))
    else:
        print("=" * 60)
        print(" OpenDatasets Preparatory Taxonomy Registry Audit")
        print("=" * 60)
        print(f" Datasets Audited:            {report['total_datasets']}")
        print(f" Unique Raw Tasks:            {report['unique_raw_tasks']}")
        print(f" Canonical Mapped Tasks:      {report['covered_raw_tasks']} ({report['task_coverage_ratio']*100:.1f}%)")
        print(f" Unresolved/Domain Tasks:     {report['unresolved_raw_tasks']}")
        print(f" Canonical Task Families:     {report['canonical_families_count']}")
        print(f" Active Families in Catalog:  {report['active_canonical_families']}")
        print(f" Unique Raw Tags:             {report['unique_raw_tags']}")
        print(f" Tag Synonym Mappings:        {report['normalized_synonyms_count']}")
        print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
