import { Finale } from "./pages/Finale";
import { Guide } from "./pages/Guide";
import { Home } from "./pages/Home";
import { Insights } from "./pages/Insights";
import { MissionControl } from "./pages/MissionControl";
import { Purple } from "./pages/Purple";
import { Report } from "./pages/Report";
import { Setup } from "./pages/Setup";
import { TeamRoom } from "./pages/TeamRoom";
import { Tournament } from "./pages/Tournament";
import { IntakeCreate, WorkflowWizard } from "./pages/WorkflowWizard";
import { Shell } from "./components/Shell";
import { Notice } from "./components/ui";
import { useRoute } from "./lib/router";
import { TOPOLOGIES, type Topology } from "./lib/types";

// Routes:
//   #/                         Mission Select
//   #/team/<team_id>           Team Room
//   #/team/<team_id>/setup     Mission Setup (?topology=tree preselects one)
//   #/mission/<id>             Mission Control (live, then replay)
//   #/mission/<id>/report      Report Card
//   #/purple/<campaign_id>     Purple campaign scoreboard
//   #/finale/<finale_id>       Build -> Break -> Fix
//   #/auto/<tournament_id>     Auto tournament: progress, leaderboard, Pareto, recommendation
//   #/insights                 History per team x topology and the Advisor's picks
export function App() {
  const { parts, query } = useRoute();
  const [section, id, sub] = parts;

  if (!section) return <Home />;
  if (section === "team" && id && !sub) return <TeamRoom teamId={id} />;
  if (section === "team" && id && sub === "setup") {
    const wanted = query.get("topology");
    const topology = TOPOLOGIES.includes(wanted as Topology) ? (wanted as Topology) : null;
    return <Setup key={`${id}-${topology}`} teamId={id} initialTopology={topology} />;
  }
  if (section === "mission" && id && !sub) return <MissionControl key={id} missionId={id} />;
  if (section === "mission" && id && sub === "report") return <Report key={id} missionId={id} />;
  if (section === "purple" && id && !sub) return <Purple key={id} campaignId={id} />;
  if (section === "finale" && id && !sub) return <Finale key={id} finaleId={id} />;
  if (section === "auto" && id && !sub) return <Tournament key={id} tournamentId={id} />;
  if (section === "insights" && !id) return <Insights />;
  if (section === "guide" && !id) return <Guide />;
  if (section === "onboard" && !id) return <IntakeCreate />;
  if (section === "workflow" && id && !sub) return <WorkflowWizard key={id} workflowId={id} />;
  return (
    <Shell>
      <Notice tone="error">
        There is no page at this address. <a href="#/">Back to Mission Select</a>
      </Notice>
    </Shell>
  );
}
