# KAFKA-21515 impact on LittleHorse with Kafka Streams 4.4.0

Research date: December 1, 2026. LittleHorse checkout: `73a78ed20c28a599f7b6f9ba52ed5a20ea820b15` (`1.4.0-SNAPSHOT`). This is source analysis, not an incident diagnosis or a reproduction against a running Kafka cluster. Deployment configuration and broker binaries were not inspected.

## Assessment

**The default configuration in this LittleHorse checkout does not exercise KAFKA-21515.** Kafka Streams 4.4.0 defaults to `group.protocol=classic`; LittleHorse does not change that default or configure `group.instance.id`. The defect is in the broker's Streams group heartbeat/static member replacement path. An upgrade of the client library to 4.4.0 alone does not select that path. [Kafka protocol default](https://github.com/apache/kafka/blob/4.4.0/streams/src/main/java/org/apache/kafka/streams/StreamsConfig.java#L608), [LittleHorse configuration](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1068), [broker heartbeat handler](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L2067).

**A deployment that explicitly enables both `group.protocol=streams` and static membership needs further scrutiny.** On affected brokers, a rejected static member replacement can poison an assignment cache and leave a subsequent valid replacement without its inherited tasks. Both the broker version and effective client settings matter. Static membership under the Streams protocol requires Kafka 4.4 or newer clients and brokers. [Kafka static membership documentation](https://kafka.apache.org/44/streams/developer-guide/config-streams/#groupinstanceid), [KAFKA-21515](https://issues.apache.org/jira/browse/KAFKA-21515).

## Upstream behavior and root cause

The failure sequence uses three different member IDs sharing the same static `group.instance.id`:

1. Member A owns tasks and temporarily leaves with `memberEpoch=-2`, preserving its static identity and assignments.
2. Before the session expires, B attempts to replace A. The coordinator moves the cached assignment entry from A's member ID to B's member ID.
3. A later validation rejects B, for example because its topology differs while its topology epoch is unchanged. The persisted member replacement is not applied, but the cache relabel remains.
4. C rejoins with the correct topology, the same static identity and process ID, and another new member ID. The coordinator tries to transfer A's cached assignment, but that entry is now under B. C receives an empty assignment.

This follows the issue's reported scenario and the ordering in the 4.4.0 broker: `relabelRefinedAssignment()` precedes `maybeUpdateTopology()` and task validation. The eventual lookup uses `getOrDefault(memberId, TasksTuple.EMPTY)`. [Issue scenario](https://issues.apache.org/jira/browse/KAFKA-21515), [early cache mutation](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L2117), [topology validation](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L2170), [task validation](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L2211), [empty fallback](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L2314).

The November 21 maintainer comment broadens the trigger to invalid owned-task validation and clarifies recovery: retrying with the same rejected member ID can heal it; rejoining with another member ID can remain empty until the next epoch bump. Therefore, treating this as one harmless empty heartbeat response understates the possible processing interruption. [Maintainer comment](https://issues.apache.org/jira/browse/KAFKA-21515?focusedCommentId=18148489&page=com.atlassian.jira.plugin.system.issuetabpanels:comment-tabpanel#comment-18148489).

The damaged state is an in-memory assignment cache. The source and issue establish an assignment/availability problem; they do not demonstrate deletion of workflow records or RocksDB/changelog corruption. LittleHorse's exactly-once processing setting does not repair task assignment or guarantee processing progress. [Cache implementation](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/streams/StreamsGroup.java#L619), [LittleHorse EOS setting](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1073).

### Additional broker prerequisite

In the exact 4.4.0 broker source, the intermediate cache is populated only when the effective broker/group warmup count is greater than zero. The related KAFKA-21707 reports that the broker default is `group.streams.num.warmup.replicas=2`, even though the 4.4.0 refiner itself is a no-op. Disabling broker/group warmups takes the uncached path. [Cache gate](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L4599), [uncached path](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L4530), [KAFKA-21707](https://issues.apache.org/jira/browse/KAFKA-21707).

The exact settings are broker `group.streams.num.warmup.replicas=0` or per-group `streams.num.warmup.replicas=0`; both are internal settings in 4.4.0. This prevents new cache population. It should not be assumed to immediately clear an already poisoned cache: the handler can reuse an existing entry for the current assignment epoch before it reaches refinement. Recovery must be checked separately. [Broker setting](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupCoordinatorConfig.java#L424), [group setting](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupConfig.java#L311), [existing cache lookup](https://github.com/apache/kafka/blob/4.4.0/group-coordinator/src/main/java/org/apache/kafka/coordinator/group/GroupMetadataManager.java#L4574).

This is separate from LittleHorse's client setting `max.warmup.replicas`, whose default is 4. Kafka Streams ignores that client setting under `group.protocol=streams`. Setting `LHS_STREAMS_NUM_WARMUP_REPLICAS=0` therefore does not establish that the broker cache is disabled. [LittleHorse setting](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1190), [Kafka compatibility checks](https://github.com/apache/kafka/blob/4.4.0/streams/src/main/java/org/apache/kafka/streams/StreamsConfig.java#L1631).

## Mapping the prerequisites to LittleHorse

| Prerequisite or relevant behavior | Evidence in this checkout | Consequence |
| --- | --- | --- |
| Kafka Streams 4.4.0 client | `kafkaVersion=4.4.0`; server uses it for both `kafka-clients` and `kafka-streams`. | Confirms client version, not broker version. |
| Streams rebalance protocol | Neither core nor timer explicitly sets `group.protocol`. Kafka's default is `classic`. | Default deployment avoids the affected handler. |
| Static membership | No built-in assignment of `group.instance.id`. | Default deployment also lacks static replacement. |
| Stable process identity | `LHS_INSTANCE_ID` writes `kafka-streams-process-metadata` and contributes to `client.id`. | Stable process ID is distinct from `group.instance.id`; it does not by itself enable static membership. |
| Retained member on shutdown | Core closes with `leaveGroup(true)`. The optional timer client uses plain `close()`. | Successful normal core shutdown explicitly leaves the group, providing another break in the reported retained-member sequence. Other leave/failure paths still need assessment if Streams/static membership are enabled. |
| Fixed Kafka topology | `LHServer` constructs `ServerTopologyV2`. Workflow specifications are stored as metadata. | Registering a new `WfSpec` is not a Kafka topology change and does not by itself trigger this bug. |
| Separate timer application | `LHS_X_ENABLE_TIMER_STREAMS` defaults to `false`; timers also execute inside the core topology. | Disabled separate timer Streams does not mean core timers are unaffected by a core task outage. |

Local sources: [version](../../gradle.properties#L3), [server dependencies](../../server/build.gradle#L127), [core and timer construction](../../server/src/main/java/io/littlehorse/server/LHServer.java#L85), [process identity override](../../server/src/main/java/io/littlehorse/server/LHServer.java#L205), [client ID](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1252), [shutdown](../../server/src/main/java/io/littlehorse/server/LHServer.java#L240), [Kafka topology](../../server/src/main/java/io/littlehorse/server/streams/ServerTopologyV2.java#L133), [workflow metadata write](../../server/src/main/java/io/littlehorse/common/model/metadatacommand/subcommand/PutWfSpecRequestModel.java#L89), [timer flag](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1280), [core timer initialization](../../server/src/main/java/io/littlehorse/server/streams/topology/core/processors/CommandProcessor.java#L125).

For shutdown semantics, Kafka 4.4.0 maps the deprecated `leaveGroup(true)` API to `LEAVE_GROUP`; the Streams consumer then chooses epoch `-1`, rather than the retained-static-member epoch `-2`. Plain close with a static member uses the default retained-membership behavior. This is a mitigating property of the successful core shutdown path, not a universal exclusion for every crash, reconnect, or membership transition. [Kafka close mapping](https://github.com/apache/kafka/blob/4.4.0/streams/src/main/java/org/apache/kafka/streams/KafkaStreams.java#L1696), [consumer membership behavior](https://github.com/apache/kafka/blob/4.4.0/clients/src/main/java/org/apache/kafka/clients/consumer/internals/StreamsMembershipManager.java#L509).

### Overrides that change exposure

LittleHorse converts the suffix of each override key to lowercase and replaces underscores with dots. Generic overrides apply in the shared base config; core overrides apply afterward. These keys can therefore enable the affected prerequisites:

```properties
# Core only; illustrative values, not a recommendation to enable these settings.
LHS_CORE_KS_CONFIG_GROUP_PROTOCOL=streams
LHS_CORE_KS_CONFIG_GROUP_INSTANCE_ID=<stable-unique-instance-id>

# Shared base settings for core and the optional timer application.
LHS_KAFKA_CONFIG_GROUP_PROTOCOL=streams
LHS_KAFKA_CONFIG_GROUP_INSTANCE_ID=<stable-unique-instance-id>
```

Application IDs are `<LHS_CLUSTER_ID>-core` and `<LHS_CLUSTER_ID>-timer`; the same generic static ID is scoped to separate groups. Kafka appends a thread index to the configured static ID. Inspect the effective top-level Streams setting `group.protocol`, rather than assuming that an ordinary consumer setting selects the Streams rebalance protocol. [Override conversion and precedence](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1236), [core overrides](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1111), [application IDs](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L460), [Kafka static ID handling](https://kafka.apache.org/44/streams/developer-guide/config-streams/#groupinstanceid).

The repository also illustrates why client and broker versions must be checked separately: `local-dev/setup.sh` uses `apache/kafka:4.1.0`, while the standalone Dockerfile defaults to Kafka `4.3.1`. Neither identifies the brokers in a real deployment. [Local development image](../../local-dev/setup.sh#L14), [standalone default](../../docker/standalone/Dockerfile#L15).

## Expected operational impact if a deployment triggers it

These are implications of missing LittleHorse Streams tasks, not a reproduction of the issue against LittleHorse:

- **Workflow progress:** affected core partitions cannot process workflow commands, advance runs, schedule new worker tasks, or apply task results while they have no active processor. Other assigned partitions may continue. The impact follows partition ownership, not tenant boundaries. [Command execution](../../server/src/main/java/io/littlehorse/server/streams/topology/core/processors/CommandProcessor.java#L187), [core sources and processor](../../server/src/main/java/io/littlehorse/server/streams/ServerTopologyV2.java#L151).
- **Timers:** core timer scans and delivery depend on an initialized active core task and its punctuator, so timer-driven transitions can be delayed with that task. The optional separate timer application has its own assignment exposure. [Background timer jobs and punctuator](../../server/src/main/java/io/littlehorse/server/streams/topology/core/processors/CommandProcessor.java#L118), [timer delivery processor](../../server/src/main/java/io/littlehorse/server/streams/topology/core/TimerCoreProcessor.java#L16).
- **API responses:** unavailable ownership/store metadata can produce `UNAVAILABLE`; commands already produced may wait for processing, and task claims can time out. A successful Kafka produce does not prove the command was executed. [Ownership lookup](../../server/src/main/java/io/littlehorse/server/streams/BackendInternalComms.java#L205), [store availability](../../server/src/main/java/io/littlehorse/server/streams/BackendInternalComms.java#L319), [command completion](../../server/src/main/java/io/littlehorse/server/streams/CommandSender.java#L155), [task claim failure](../../server/src/main/java/io/littlehorse/server/streams/CommandSender.java#L110).
- **Health checks:** readiness accepts both `RUNNING` and `REBALANCING` and does not verify expected task ownership. Liveness also does not prove processing progress. A pod can therefore remain eligible for traffic while required partitions are unavailable. Compare `/status` active task lists across the cluster with expected partition coverage, lag, and a workflow canary. An empty assignment alone can be legitimate when there are more consumers than tasks. [Readiness/liveness](../../server/src/main/java/io/littlehorse/server/monitoring/HealthService.java#L144), [status task lists](../../server/src/main/java/io/littlehorse/server/monitoring/health/ServerHealthState.java#L59), [default health endpoints](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L515).

## Fix status and practical action

Live Jira REST data retrieved on December 1 reports KAFKA-21515 **In Progress**, unresolved, with affected version **4.4.0** and fix targets **4.4.1 / 4.5.0**. PR **24435** targets `trunk`, is open and unmerged, and delays the cache relabel until request validation succeeds. The December 1 maintainer comment points to KAFKA-21707 for the 4.4 branch. Its PR **24463** targets `4.4`, is also open and unmerged, and bypasses the no-op refiner/cache. KAFKA-21707 is **Patch Available**, unresolved. Fix targets and a maintainer's intended branch strategy do not establish a shipped fix. [Live issue metadata and comments](https://issues.apache.org/jira/rest/api/2/issue/KAFKA-21515), [PR 24435](https://github.com/apache/kafka/pull/24435), [KAFKA-21707](https://issues.apache.org/jira/browse/KAFKA-21707), [4.4 PR 24463](https://github.com/apache/kafka/pull/24463).

Recommended action for this checkout:

1. **Continue using the existing classic protocol for this issue.** There is no evidence here that KAFKA-21515 requires downgrading LittleHorse's 4.4.0 client dependency or changing workflow code.
2. **Before adopting Streams protocol plus static membership, verify broker patch status and effective settings.** Include both override families, per-instance static identity, coordinator warmup settings, and the optional timer application. A fixed client version alone cannot repair this broker-side defect.
3. **For an already affected deployment, follow broker-side remediation.** KAFKA-21707 documents disabling warmups as a workaround; this must target broker/group configuration, not LittleHorse's ignored client warmup setting. A new-member restart is not a guaranteed recovery while the bad assignment epoch remains. Validate the restoration of expected task coverage and workflow progress. [Broker workaround](https://issues.apache.org/jira/browse/KAFKA-21707), [recovery limits](https://issues.apache.org/jira/browse/KAFKA-21515?focusedCommentId=18148489&page=com.atlassian.jira.plugin.system.issuetabpanels:comment-tabpanel#comment-18148489).
4. **Validate a future broker fix with the actual failing sequence.** An isolated integration test should cover A's retained leave, B's rejected replacement, and C's valid replacement with a new member ID; check assignment inheritance and LittleHorse command/timer progress. Ordinary successful rolling restart tests do not cover the rejected-request mutation.

## Evidence and limitations

- Read the complete live issue discussion (five comments), the linked issue, current PR metadata, and Kafka's exact `4.4.0` source. The rendered Jira/GitHub pages initially returned stale metadata; live REST responses superseded those snapshots.
- Confirmed the retrieved Kafka `StreamsConfig.java` is byte-identical to the locally cached `kafka-streams-4.4.0-sources.jar` version (SHA-256 `9eeace37c8bce7877ea1a66d62a7d4142b99734bb9bf41203ae45159365759b1`).
- Ran a standalone, broker-free configuration probe with the cached Kafka 4.4.0 binaries: the defaults resolve to protocol `classic` and static instance ID `null`; explicitly configured `streams` and `group.instance.id=probe-static` resolve to protocol `streams` and main-consumer instance ID `probe-static-1`.
- Inspected LittleHorse configuration, override translation, process identity, topology construction, shutdown, command completion, and health reporting. No server or SDK implementation changed; no build or E2E tests were run for this research-only change.
- Production exposure remains conditional on actual runtime overrides, broker binaries, coordinator configuration, and membership history. Repository defaults establish the default assessment, not the state of an unspecified deployment.
