# Edge AI methodology scope and evidence

User request: English Chapter3 section3.5 EdgeAI Pipeline, conceptual design and experimental setup, natural academic prose, editable flow diagrams. Number3.5 is retained as requested. Existing firmware-design chapter is preserved in its own folder.

## Source-backed acquisition facts

- `proj_cm55/deepcraft/deepcraft_demo.c:15-32`:3axes*20channels+8metadata=68F32 channels,100Hz nominal publication/10ms period. Publication rate is not the physical conversion rate of every sensor.
- `proj_cm55/main.c:114-128`: mailbox consumer and USB protocol tasks; no trained model invocation in this entry point. Embedded inference is marked planned throughout the new chapter and deployment diagrams.
- `proj_cm33_ns/services/cm55_datalog_producer.c`; `shared/cm55_datalog_shared.h`; `proj_cm55/datalog/cm55_datalog.c`: M33 records transferred through shared memory to M55/RAM and USB acquisition. No persistent on-board data storage claimed.
- `docs/scara_visual_programming/thesis/edge_ai_reference_notes.md`: distinguishes drive-supply current from internal phase/torque current and explains limits of external literature. No literature accuracy transferred to this robot.

## User-specified experiment versus proposed controls

User specified: current-based payload regression,1D-CNN candidate, box payload,5g added between mass levels, lower threshold for suspected failed pick, upper threshold for process overload.

The chapter proposes repeat sessions per mass, reference weighing including box but excluding gripper, separate no-object condition, fixed identification motion, recorded order, session-grouped splits before windowing, training-only scaling and validation-only selection of model/limits. These are methodological design commitments, not claims that trials or training have been completed. No load range, repeat count, sample-window length, architecture depth, split ratio, threshold values or achieved accuracy is invented.

Mass/session labels are excluded from inputs. Test sessions cannot affect scaling, model selection or acceptance limits. Estimated mass exactly at either limit falls in the acceptable interval; invalid data yield unavailable, not zero. The5g increment does not establish5g resolution.

## Diagram generation

Three pages, native draw.io plus SVG and PNG. Uses the existing corrected vector renderer and explicit triangle arrowheads, avoiding SVG2 marker orientation ambiguity. All29 arrowheads are checked against their terminal segment. Vector workflow selected because the requested assets are editable technical diagrams, not bitmap illustrations. No image-generation API used.

Evidence level: document/source and generated-artifact checks only. No training, firmware build, deployment, flash, robot motion or live I/O operation performed for this writing task.

Validation: three-page draw.io passed the skill validator; all three SVG/PNG figures were checked visually and all29 arrowheads checked geometrically. Markdown contains three existing image references and two tables. Independent Luna/xhigh audit re-review PASS after experimental wording was made explicitly planned. Absolute image paths support the desktop preview; insert the supplied PNG/SVG files separately when transferring the text into the thesis.
