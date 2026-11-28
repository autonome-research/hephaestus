// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// `CamStatusPanel` — the recorded CAM projection (backend
// `server/src/hephaestus/http/cam_projection.py`, `backend/API-CONTRACT.md`),
// a subsection of the inspector's checks tab kept strictly separate from the
// ordinary CHECKS badges (`ChecksPanel`).
//
// THE ROUTE IS DELIBERATELY WEAKER THAN THE NATIVE CHECK. The web process
// cannot verify the native dependency closure on a read, so this endpoint
// NEVER reports a current verified clean result: an undrifted historical
// record reads `unknown`, not green. Consequently this panel maps the five
// server statuses onto the five NON-pass badge states one-to-one — `pass` is
// unreachable from this file — and `measurement_state` renders as the
// historical persisted state it is, never as a present-tense safety claim.
//
// NOTHING IS RECOMPUTED. Every number, verdict, hash and reason is the
// server's own value behind a `<Fact>` whose `data-source` names the wire
// path it was read from (`heph/no-derived-fact`: static literals only, so a
// list entry reads `cam.status.setups[].…`, the same convention as
// `checks.report.checks[].measured`). A null renders as "unavailable", never
// as an empty pass. There is NO run/retry control here on purpose: this
// slice has no supported initiation route, and a GET's readiness is not
// proof the normal web/agent process can start a native check.

import type { CamSetupRow, CamStatusDocument, CamStatusValue } from "../../api/types";
import { useCamStatus } from "../../api/queries";
import { copy } from "../../copy";
import {
  Badge,
  DataTable,
  EmptyState,
  Panel,
  PanelBody,
  PanelHeader,
  PanelNote,
  type BadgeStatus,
} from "../../system";
import { Fact } from "../Fact";
import { RefusalBanner } from "../RefusalBanner";
import styles from "./panels.module.css";

/**
 * The five server statuses onto §4.7's five non-pass badge states, one-to-one
 * so no two CAM statuses share an icon or a colour and `pass` is
 * unrepresentable. The map is total; the fallback is `info`, never green.
 */
const CAM_BADGE: Readonly<Record<CamStatusValue, BadgeStatus>> = {
  not_checked: "not_run",
  unknown: "info",
  stale: "dirty",
  refused: "error",
  partial: "fail",
};

function camBadge(status: string): BadgeStatus {
  return CAM_BADGE[status as CamStatusValue] ?? "info";
}

function statusWord(status: string): string {
  return copy.cam.status[status] ?? copy.cam.unavailable;
}

/** One serialized setup row, with its captured declaration and sampled facts. */
function CamSetupRowView({ row }: { row: CamSetupRow }): React.JSX.Element {
  const declaration = row.setup_declaration ?? null;
  const epoch = row.epoch ?? null;
  const coverage = row.coverage ?? null;
  const roundTrip = row.round_trip ?? null;
  const simulation = row.simulation ?? null;
  const budgets = row.simulation_budgets ?? null;
  const collision = row.collision ?? null;

  return (
    <li className={`${styles["row"]} ${styles["camRow"]}`} data-cam-setup={row.setup ?? ""}>
      <Badge status={camBadge(row.status)} data-cam-status={row.status}>
        <Fact source="cam.status.setups[].status" value={row.status}>
          {statusWord(row.status)}
        </Fact>
      </Badge>
      <span className={styles["rowValue"]}>
        <span className={styles["name"]}>
          <Fact source="cam.status.setups[].setup" value={row.setup} mono>
            {row.setup ?? copy.cam.unavailable}
          </Fact>
        </span>{" "}
        <span className={styles["why"]}>{copy.cam.statusExplain[row.status] ?? ""}</span>{" "}
        <span className={styles["muted"]}>
          {copy.cam.reason}:{" "}
          <Fact source="cam.status.setups[].reason" value={row.reason} mono>
            {row.reason ?? copy.cam.unavailable}
          </Fact>{" "}
          · {copy.cam.measurementState}:{" "}
          <Fact source="cam.status.setups[].measurement_state" value={row.measurement_state} mono>
            {row.measurement_state ?? copy.cam.unavailable}
          </Fact>
        </span>
        {row.stale_inputs.length > 0 ? (
          <span className={styles["muted"]}>
            {" "}
            {copy.cam.staleInputs}:{" "}
            {row.stale_inputs.map((input, index) => (
              <Fact key={index} source="cam.status.setups[].stale_inputs[]" value={input} mono />
            ))}
          </span>
        ) : null}
        {row.status === "stale" ? (
          <span className={styles["why"]}> {copy.cam.staleNote}</span>
        ) : null}
      </span>

      <details className={styles["camProvenance"]} data-cam-provenance="">
        <summary>{copy.cam.provenance}</summary>

        <DataTable
          as="div"
          rows={[
            {
              key: "source_artifact_ref",
              label: copy.cam.sourceArtifact,
              value: (
                <Fact source="cam.status.setups[].source_artifact_ref" value={row.source_artifact_ref ?? null} mono>
                  {(row.source_artifact_ref ?? null) === null ? copy.cam.unavailable : undefined}
                </Fact>
              ),
            },
            {
              key: "program_sha256",
              label: copy.cam.programDigest,
              value: (
                <Fact source="cam.status.setups[].program_sha256" value={row.program_sha256 ?? null} mono>
                  {(row.program_sha256 ?? null) === null ? copy.cam.unavailable : undefined}
                </Fact>
              ),
            },
            {
              key: "native_toolchain",
              label: copy.cam.nativeToolchain,
              value: (
                <Fact source="cam.status.setups[].native_toolchain" value={row.native_toolchain ?? null} mono>
                  {(row.native_toolchain ?? null) === null ? copy.cam.unavailable : undefined}
                </Fact>
              ),
            },
          ]}
        />

        <DataTable
          as="div"
          rows={[
            {
              key: "config",
              label: `${copy.cam.epoch}: ${copy.cam.epochConfig}`,
              value: (
                <Fact source="cam.status.setups[].epoch.config_sha256" value={epoch?.config_sha256 ?? null} mono>
                  {epoch?.config_sha256 ?? copy.cam.unavailable}
                </Fact>
              ),
            },
            {
              key: "registries",
              label: `${copy.cam.epoch}: ${copy.cam.epochRegistries}`,
              value: (
                <Fact source="cam.status.setups[].epoch.registries_sha256" value={epoch?.registries_sha256 ?? null} mono>
                  {epoch?.registries_sha256 ?? copy.cam.unavailable}
                </Fact>
              ),
            },
            {
              key: "declarations",
              label: `${copy.cam.epoch}: ${copy.cam.epochDeclarations}`,
              value: epoch == null ? (
                <span className={styles["muted"]}>{copy.cam.unavailable}</span>
              ) : (
                <>
                  {Object.entries(epoch.declarations_sha256).map(([name, digest]) => (
                    <Fact key={name} source="cam.status.setups[].epoch.declarations_sha256[]" value={digest} mono>
                      {name}={digest ?? copy.cam.unavailable}{" "}
                    </Fact>
                  ))}
                </>
              ),
            },
            {
              key: "generations",
              label: `${copy.cam.epoch}: ${copy.cam.epochGenerations}`,
              value: epoch == null ? (
                <span className={styles["muted"]}>{copy.cam.unavailable}</span>
              ) : (
                <>
                  {Object.entries(epoch.generations).map(([name, generation]) => (
                    <Fact key={name} source="cam.status.setups[].epoch.generations[]" value={generation}>
                      {name}={generation ?? copy.cam.unavailable}{" "}
                    </Fact>
                  ))}
                </>
              ),
            },
            {
              key: "parts",
              label: `${copy.cam.epoch}: ${copy.cam.epochParts}`,
              value: epoch == null || Object.keys(epoch.parts).length === 0 ? (
                <span className={styles["muted"]}>{copy.cam.none}</span>
              ) : (
                <>
                  {Object.entries(epoch.parts).map(([name, refs]) => (
                    <span key={name}>
                      <Fact source="cam.status.setups[].epoch.parts[].artifact_ref" value={refs.artifact_ref} mono>
                        {refs.artifact_ref ?? copy.cam.unavailable}
                      </Fact>{" "}
                      <Fact source="cam.status.setups[].epoch.parts[].bundle_ref" value={refs.bundle_ref} mono>
                        {refs.bundle_ref ?? copy.cam.unavailable}
                      </Fact>{" "}
                    </span>
                  ))}
                </>
              ),
            },
          ]}
        />

        {declaration != null ? (
          <DataTable
            as="div"
            rows={[
              {
                key: "stock_id",
                label: `${copy.cam.declaration}: ${copy.cam.stock}`,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.stock_id" value={declaration.stock_id} mono>
                    {declaration.stock_id ?? copy.cam.unavailable}
                  </Fact>
                ),
              },
              {
                key: "fixture_id",
                label: `${copy.cam.declaration}: ${copy.cam.fixture}`,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.fixture_id" value={declaration.fixture_id} mono>
                    {declaration.fixture_id ?? copy.cam.unavailable}
                  </Fact>
                ),
              },
              {
                key: "wcs_id",
                label: `${copy.cam.declaration}: ${copy.cam.wcs}`,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.wcs_id" value={declaration.wcs_id} mono>
                    {declaration.wcs_id ?? copy.cam.unavailable}
                  </Fact>
                ),
              },
              {
                key: "spindle_axis",
                label: copy.cam.spindleAxis,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.spindle_axis" value={declaration.spindle_axis}>
                    {declaration.spindle_axis ?? copy.cam.unavailable}
                  </Fact>
                ),
              },
              {
                key: "assumed",
                label: copy.cam.declarationAssumed,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.assumed" value={declaration.assumed}>
                    {declaration.assumed == null ? copy.cam.unavailable : String(declaration.assumed)}
                  </Fact>
                ),
              },
              {
                key: "stock_kind",
                label: `${copy.cam.stock} kind`,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.stock.kind" value={declaration.stock.kind}>
                    {declaration.stock.kind ?? copy.cam.unavailable}
                  </Fact>
                ),
              },
              {
                key: "stock_material",
                label: `${copy.cam.stock} material`,
                value: (
                  <Fact source="cam.status.setups[].setup_declaration.stock.material" value={declaration.stock.material}>
                    {declaration.stock.material ?? copy.cam.unavailable}
                  </Fact>
                ),
              },
              {
                key: "wcs",
                label: copy.cam.wcs,
                value: (
                  <>
                    <Fact source="cam.status.setups[].setup_declaration.wcs.code" value={declaration.wcs.code} mono>
                      {declaration.wcs.code ?? copy.cam.unavailable}
                    </Fact>{" "}
                    <Fact source="cam.status.setups[].setup_declaration.wcs.datum" value={declaration.wcs.datum} mono>
                      {declaration.wcs.datum ?? copy.cam.unavailable}
                    </Fact>{" "}
                    <Fact source="cam.status.setups[].setup_declaration.wcs.z_zero" value={declaration.wcs.z_zero} mono>
                      {declaration.wcs.z_zero ?? copy.cam.unavailable}
                    </Fact>
                  </>
                ),
              },
              {
                key: "fixture_members",
                label: copy.cam.fixtureMembers,
                value: declaration.fixture_members.length === 0 ? (
                  <span className={styles["muted"]}>{copy.cam.none}</span>
                ) : (
                  <>
                    {declaration.fixture_members.map((member, memberIndex) => (
                      <Fact
                        key={memberIndex}
                        source="cam.status.setups[].setup_declaration.fixture_members[]"
                        value={JSON.stringify(member)}
                        mono
                      />
                    ))}
                  </>
                ),
              },
            ]}
          />
        ) : null}

        {row.operations == null || row.operations.length === 0 ? (
          <p>{copy.cam.operations}: <span className={styles["muted"]}>{row.operations == null ? copy.cam.unavailable : copy.cam.none}</span></p>
        ) : (
          <DataTable
            as="div"
            rows={row.operations.map((operation, operationIndex) => ({
              key: `operation-${operationIndex}`,
              label: `${copy.cam.operations} ${operationIndex}`,
              value: (
                <>
                  <Fact source="cam.status.setups[].operations[].op" value={operation.op} mono>
                    {operation.op ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].operations[].tool" value={operation.tool} mono>
                    {operation.tool ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].operations[].moves" value={operation.moves}>
                    {operation.moves ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].operations[].samples" value={operation.samples}>
                    {operation.samples ?? copy.cam.unavailable}
                  </Fact>
                </>
              ),
            }))}
          />
        )}

        <DataTable
          as="div"
          rows={[
            {
              key: "coverage",
              label: copy.cam.coverage,
              value: (
                <>
                  <Fact source="cam.status.setups[].coverage.verdict" value={coverage?.verdict ?? null} mono>
                    {coverage?.verdict ?? copy.cam.unavailable}
                  </Fact>
                  {coverage != null ? (
                    <>
                      {(["covered", "uncovered", "occlusions"] as const).map((section) => (
                        <span key={section}>
                          {" "}
                          {section === "covered"
                            ? copy.cam.coverageCovered
                            : section === "uncovered"
                              ? copy.cam.coverageUncovered
                              : copy.cam.coverageOcclusions}
                          :{" "}
                          {coverage[section] == null || coverage[section].length === 0 ? (
                            <span className={styles["muted"]}>{coverage[section] == null ? copy.cam.unavailable : copy.cam.none}</span>
                          ) : (
                            (coverage[section] ?? []).map((item, itemIndex) => (
                              <span key={itemIndex}>
                                <Fact source="cam.status.setups[].coverage.items[].tag" value={item.tag} mono>
                                  {item.tag ?? copy.cam.unavailable}
                                </Fact>{" "}
                                <Fact source="cam.status.setups[].coverage.items[].operation" value={item.operation} mono>
                                  {item.operation ?? copy.cam.unavailable}
                                </Fact>{" "}
                                <Fact source="cam.status.setups[].coverage.items[].reason" value={item.reason} mono>
                                  {item.reason ?? copy.cam.unavailable}
                                </Fact>{" "}
                              </span>
                            ))
                          )}
                        </span>
                      ))}
                    </>
                  ) : null}
                </>
              ),
            },
            {
              key: "round_trip",
              label: copy.cam.roundTrip,
              value: (
                <>
                  <Fact source="cam.status.setups[].round_trip.verdict" value={roundTrip?.verdict ?? null} mono>
                    {roundTrip?.verdict ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].round_trip.moves" value={roundTrip?.moves ?? null}>
                    {roundTrip?.moves ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].round_trip.parsed_moves" value={roundTrip?.parsed_moves ?? null}>
                    {roundTrip?.parsed_moves ?? copy.cam.unavailable}
                  </Fact>
                </>
              ),
            },
            {
              key: "simulation",
              label: copy.cam.simulation,
              value: (
                <>
                  <Fact source="cam.status.setups[].simulation.verdict" value={simulation?.verdict ?? null} mono>
                    {simulation?.verdict ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.a_only_mm3" value={simulation?.a_only_mm3 ?? null}>
                    a_only_mm3={simulation?.a_only_mm3 ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.b_only_mm3" value={simulation?.b_only_mm3 ?? null}>
                    b_only_mm3={simulation?.b_only_mm3 ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.common_mm3" value={simulation?.common_mm3 ?? null}>
                    common_mm3={simulation?.common_mm3 ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.iou" value={simulation?.iou ?? null}>
                    iou={simulation?.iou ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.max_deviation_mm" value={simulation?.max_deviation_mm ?? null}>
                    max_deviation_mm={simulation?.max_deviation_mm ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.samples_evaluated" value={simulation?.samples_evaluated ?? null}>
                    samples_evaluated={simulation?.samples_evaluated ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation.min_resolvable_mm3" value={simulation?.min_resolvable_mm3 ?? null}>
                    min_resolvable_mm3={simulation?.min_resolvable_mm3 ?? copy.cam.unavailable}
                  </Fact>
                </>
              ),
            },
            {
              key: "budgets",
              label: copy.cam.budgets,
              value: budgets == null ? (
                <span className={styles["muted"]}>{copy.cam.unavailable}</span>
              ) : (
                <>
                  <Fact source="cam.status.setups[].simulation_budgets.gouge_budget_mm3" value={budgets.gouge_budget_mm3}>
                    gouge_budget_mm3={budgets.gouge_budget_mm3 ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation_budgets.rest_budget_mm3" value={budgets.rest_budget_mm3}>
                    rest_budget_mm3={budgets.rest_budget_mm3 ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation_budgets.rejects_mm3" value={budgets.rejects_mm3}>
                    rejects_mm3={budgets.rejects_mm3 ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].simulation_budgets.max_deviation_mm" value={budgets.max_deviation_mm}>
                    max_deviation_mm={budgets.max_deviation_mm ?? copy.cam.unavailable}
                  </Fact>
                </>
              ),
            },
            {
              key: "collision",
              label: copy.cam.collision,
              value: (
                <>
                  <Fact source="cam.status.setups[].collision.verdict" value={collision?.verdict ?? null} mono>
                    {collision?.verdict ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].collision.samples_evaluated" value={collision?.samples_evaluated ?? null}>
                    samples_evaluated={collision?.samples_evaluated ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].collision.booleans_evaluated" value={collision?.booleans_evaluated ?? null}>
                    booleans_evaluated={collision?.booleans_evaluated ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].collision.potential_booleans" value={collision?.potential_booleans ?? null}>
                    potential_booleans={collision?.potential_booleans ?? copy.cam.unavailable}
                  </Fact>{" "}
                  <Fact source="cam.status.setups[].collision.subsample" value={collision?.subsample ?? null}>
                    subsample={collision?.subsample ?? copy.cam.unavailable}
                  </Fact>
                  {collision != null ? (
                    <>
                      {" "}
                      {copy.cam.collisionScene}:{" "}
                      {collision.scene == null || collision.scene.length === 0 ? (
                        <span className={styles["muted"]}>{collision.scene == null ? copy.cam.unavailable : copy.cam.none}</span>
                      ) : (
                        collision.scene.map((body, index) => (
                          <Fact key={index} source="cam.status.setups[].collision.scene[]" value={body} mono />
                        ))
                      )}{" "}
                      {copy.cam.collisionChecked}:{" "}
                      {collision.checked_bodies == null || collision.checked_bodies.length === 0 ? (
                        <span className={styles["muted"]}>{collision.checked_bodies == null ? copy.cam.unavailable : copy.cam.none}</span>
                      ) : (
                        collision.checked_bodies.map((body, index) => (
                          <Fact key={index} source="cam.status.setups[].collision.checked_bodies[]" value={body} mono />
                        ))
                      )}{" "}
                      {copy.cam.collisionNotChecked}:{" "}
                      {collision.not_checked == null || collision.not_checked.length === 0 ? (
                        <span className={styles["muted"]}>{collision.not_checked == null ? copy.cam.unavailable : copy.cam.none}</span>
                      ) : (
                        collision.not_checked.map((body, index) => (
                          <Fact key={index} source="cam.status.setups[].collision.not_checked[]" value={body} mono />
                        ))
                      )}
                    </>
                  ) : null}
                </>
              ),
            },
            {
              key: "collision_events",
              label: copy.cam.collisionEvents,
              value: row.collision_events == null || row.collision_events.length === 0 ? (
                <span className={styles["muted"]}>{row.collision_events == null ? copy.cam.unavailable : copy.cam.none}</span>
              ) : (
                <>
                  {row.collision_events.map((event, eventIndex) => (
                    <span key={eventIndex}>
                      <Fact source="cam.status.setups[].collision_events[].operation" value={event.operation} mono>
                        {event.operation ?? copy.cam.unavailable}
                      </Fact>{" "}
                      <Fact source="cam.status.setups[].collision_events[].body" value={event.body} mono>
                        {event.body ?? copy.cam.unavailable}
                      </Fact>{" "}
                      <Fact source="cam.status.setups[].collision_events[].scene_body" value={event.scene_body} mono>
                        {event.scene_body ?? copy.cam.unavailable}
                      </Fact>{" "}
                      <Fact source="cam.status.setups[].collision_events[].move" value={event.move}>
                        {event.move ?? copy.cam.unavailable}
                      </Fact>{" "}
                      <Fact source="cam.status.setups[].collision_events[].sample" value={event.sample}>
                        {event.sample ?? copy.cam.unavailable}
                      </Fact>{" "}
                      <Fact source="cam.status.setups[].collision_events[].overlap_mm3" value={event.overlap_mm3}>
                        {event.overlap_mm3 ?? copy.cam.unavailable}
                      </Fact>{" "}
                    </span>
                  ))}
                </>
              ),
            },
            {
              key: "refusal_reasons",
              label: copy.cam.refusalReasons,
              value: row.refusal_reasons == null || row.refusal_reasons.length === 0 ? (
                <span className={styles["muted"]}>{row.refusal_reasons == null ? copy.cam.unavailable : copy.cam.none}</span>
              ) : (
                <>
                  {row.refusal_reasons.map((reason, index) => (
                    <Fact key={index} source="cam.status.setups[].refusal_reasons[]" value={reason} mono>
                      {reason ?? copy.cam.unavailable}
                    </Fact>
                  ))}
                </>
              ),
            },
            {
              key: "finding_reasons",
              label: copy.cam.findingReasons,
              value: row.finding_reasons == null || row.finding_reasons.length === 0 ? (
                <span className={styles["muted"]}>{row.finding_reasons == null ? copy.cam.unavailable : copy.cam.none}</span>
              ) : (
                <>
                  {row.finding_reasons.map((reason, index) => (
                    <Fact key={index} source="cam.status.setups[].finding_reasons[]" value={reason} mono>
                      {reason ?? copy.cam.unavailable}
                    </Fact>
                  ))}
                </>
              ),
            },
          ]}
        />
      </details>
    </li>
  );
}

export interface CamStatusViewProps {
  readonly status: CamStatusDocument;
}

export function CamStatusView({ status }: CamStatusViewProps): React.JSX.Element {
  return (
    <Panel label={copy.cam.heading} data-panel="cam">
      <PanelHeader title={copy.cam.heading} level={3} />
      <PanelBody>
        {/* The server's own status, never a derived one. `unknown` must wear
            these words even when every historical verdict below it reads
            clean-looking: this GET cannot verify the native closure. */}
        <p>
          <Badge status={camBadge(status.status)} data-cam-overall-status={status.status}>
            <Fact source="cam.status.status" value={status.status}>
              {statusWord(status.status)}
            </Fact>
          </Badge>{" "}
          <Fact source="cam.status.reason" value={status.reason} mono>
            {status.reason ?? copy.cam.unavailable}
          </Fact>{" "}
          <Fact source="cam.status.partial" value={status.partial} />
        </p>
        <p className={styles["muted"]}>{copy.cam.historical}</p>
        {status.status === "stale" ? <p className={styles["why"]}>{copy.cam.staleNote}</p> : null}

        {status.setups.length === 0 && status.status === "not_checked" ? (
          <EmptyState icon="check" title={copy.cam.notCheckedTitle} body={copy.cam.notChecked} />
        ) : (
          <ul className={styles["list"]} data-cam-setups="">
            {status.setups.map((row, index) => (
              <CamSetupRowView key={row.setup ?? index} row={row} />
            ))}
          </ul>
        )}

        <PanelNote>
          <Fact source="cam.status.scope" value={status.scope}>
            {copy.cam.scope}
          </Fact>
        </PanelNote>
      </PanelBody>
    </Panel>
  );
}

export function CamStatusPanel(): React.JSX.Element {
  const status = useCamStatus();

  // A refused read is an answer with a name, and the panel shows the name.
  if (status.error !== null) return <RefusalBanner error={status.error} />;
  // Loading renders as loading. An empty setup list must never be synthesized
  // under a spinner: silence here would read as "no CAM evidence".
  if (status.data === undefined) {
    return <PanelNote>{copy.absent.loading}</PanelNote>;
  }
  return <CamStatusView status={status.data} />;
}
