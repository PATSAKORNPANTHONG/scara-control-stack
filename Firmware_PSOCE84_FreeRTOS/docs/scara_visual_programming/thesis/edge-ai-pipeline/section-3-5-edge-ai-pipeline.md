## 3.5 Edge AI pipeline

The Edge AI pipeline is designed to estimate the mass of a payload carried by the SCARA robot from its drive-supply current signals. The estimate is then compared with an acceptable mass range to identify a suspected unsuccessful pick, an acceptable payload or a process overload. Model development takes place on the host computer using DEEPCRAFT. Embedded inference on Cortex-M55, with Ethos-U55 acceleration where supported, is a planned deployment stage.

### 3.5.1 Pipeline organisation

The workflow connects data acquisition to model development and application decisions. Cortex-M33 collects current measurements and motion-related information, then publishes records to Cortex-M55 through shared memory. Cortex-M55 provides the USB live stream used to record sessions in DEEPCRAFT. Recorded sessions are checked, labelled and divided into development and test sets before preprocessing and regression modelling.

The learning target is payload mass in grams. The model produces a continuous estimate; a separate decision stage compares it with the lower and upper acceptance limits. This separation allows the mass estimate to be evaluated independently of the final pick-verification decision.

![Conceptual Edge AI pipeline](D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/thesis/edge-ai-pipeline/edge-ai-pipeline.png)

*Figure 3.5a. Conceptual Edge AI pipeline. The left column covers acquisition, the middle column covers host-side model development, and the yellow column shows the planned embedded deployment path. Dashed arrows identify that planned path.*

### 3.5.2 Experimental setup and recording procedure

The planned experiment uses a box-shaped payload that can hold additional weights. Its mass is increased in 5 g increments while its external shape and gripping arrangement remain consistent. A reference scale provides the mass label for each condition. The label includes the box and its contents and excludes the gripper. A separate no-object condition represents an unsuccessful pick; it must remain distinguishable from lifting an empty box.

For each condition, the protocol specifies a defined suction-and-lift cycle. The initial investigation holds the starting pose, lifting distance, commanded speed and acceleration constant. Recording covers the period before the lift, upward movement and settling. These phases capture the pre-lift baseline and the response during the identification movement.

Repeated sessions are planned at each mass level. Each session will retain its identifier, observed pick outcome and measured mass. Loading order and recording times will also be logged to support checks for drift during collection. The protocol restricts collection to the permitted operating range of the robot and gripping arrangement.

*Table 3.5a. Experimental conditions and recorded information.*

| Item | Conceptual arrangement | Purpose |
|---|---|---|
| Payload | One box with additional weights in 5 g increments | Vary mass while limiting changes in geometry and gripping position. |
| Reference label | Measured mass of the box and contents | Provide the regression target in grams. |
| No-object condition | Repeat the identification movement without a carried object | Represent a missing payload separately from an empty box. |
| Motion | Fixed starting pose, lift distance, speed and acceleration during the initial investigation | Reduce motion-related variation between mass levels. |
| Recording phases | Before lifting, during lifting and after settling | Preserve the signal response across the identification cycle. |
| Repetition and metadata | Independent sessions at each mass, with recording order and observed outcome retained | Support repeatability checks and session-based evaluation. |

![Payload experiment and recording cycle](D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/thesis/edge-ai-pipeline/experimental-cycle.png)

*Figure 3.5b. Planned recording cycle, with repeated sessions at each mass level before moving to the next level. No-object recordings form a separate reference condition.*

### 3.5.3 Data acquisition and preparation

INA226 devices measure the current drawn by the supply branches feeding J1, J2 and J3. These are drive-supply measurements, so the model learns their relationship with payload mass from the recorded lifting cycles. The primary candidate inputs are the per-axis current signals. Drive speed, encoder position and target position are retained as motion context and can be assessed as auxiliary inputs. The reference mass and session identifier are labels and grouping information; they are excluded from the predictor inputs.

The live interface provides 68 channels at a nominal publication rate of 100 Hz. Sensor and drive updates occur at different times, so publication at this rate does not imply a fresh measurement from every source in every row. Source age, validity and sequence information are retained to identify stale readings and gaps. Channel responses are checked before collection, and records with missing, implausible or unsuitable measurements are excluded from modelling. Validity flags alone are not treated as proof that a signal is physically correct.

Each accepted recording is associated with its measured payload mass and acquisition session. Complete sessions are assigned to training, validation and test subsets before time-window generation. This prevents overlapping or neighbouring windows from the same recording from appearing on both sides of the evaluation. Each mass level therefore requires independent sessions if it is to be represented across the subsets.

Preprocessing places the selected signals in a fixed order and scales them consistently. Scaling parameters are estimated from the training subset and reused unchanged for validation and testing. Time windows cover comparable phases of the lifting movement and remain within their assigned recording boundaries. Window length and the final feature set are determined during model development and retained with the selected model.

### 3.5.4 Regression modelling and evaluation

A 1D-CNN is used as the candidate regression model for the recorded time series. Its output is one estimated payload mass for an input window. Training uses the labelled training subset, while validation data support the selection of the model and preprocessing configuration. A simpler current-based regression provides a reference for assessing whether temporal feature learning gives a useful improvement.

The lower and upper acceptance limits are selected using the expected payload range and validation results. The model, preprocessing configuration and limits are then frozen before the held-out test set is evaluated. Test data are used to report performance and do not guide further adjustment of those choices.

Evaluation covers both the numerical mass estimate and the application decision. Mass-estimation performance is reported using error measures in grams, including MAE and RMSE, with errors examined at individual mass levels. The decision assessment records unsuccessful picks and excessive payloads that are incorrectly accepted, as well as acceptable payloads that are rejected. The 5 g loading increment is treated as an experimental spacing; the achievable discrimination must be established from these results.

### 3.5.5 Planned embedded inference and decision flow

After host-side evaluation, the selected model is prepared for the PSoC Edge target. The planned runtime uses Cortex-M55 to prepare the input window and invoke the model. Ethos-U55 accelerates compatible operations where the conversion flow supports them. Target validation must establish the converted model's numerical accuracy, memory requirements and processing time before its output is used by the application. The complete response time includes acquisition of the window as well as preprocessing and inference.

The decision stage first checks that the required input window is valid and sufficiently fresh. It then applies the retained preprocessing and obtains the mass estimate. An invalid window produces an unavailable result and does not become a zero-mass prediction.

Let the lower acceptance limit be x grams and the upper limit be y grams, with x less than y. The estimate is interpreted as follows.

*Table 3.5b. Interpretation of the estimated payload mass.*

| Condition | Reported outcome |
|---|---|
| Estimated mass below x | Underload or suspected unsuccessful pick. |
| Estimated mass from x to y, inclusive | Payload within the acceptable mass range. |
| Estimated mass above y | Process overload. |
| Required input data unavailable or unsuitable | No mass decision. |

![Planned inference and payload decision flow](D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/thesis/edge-ai-pipeline/inference-decision.png)

*Figure 3.5c. Planned inference and decision flow. Data quality is checked before estimation. The lower and upper limits convert the continuous regression output into an application result.*

The result is intended for operator feedback and for the control sequence's decision about the next step. An acceptable mass indicates consistency with the expected load during the identification movement. It does not independently confirm the strength of the vacuum grip or replace the existing control interlocks.
