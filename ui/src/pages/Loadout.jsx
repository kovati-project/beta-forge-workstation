import { NVLinkTopology } from '../components/NVLinkTopology';
import { SwitchingBanner } from '../components/SwitchingBanner';
import { LoadoutError } from '../components/LoadoutError';
import { ProfileGrid } from '../components/ProfileGrid';
import { LoadoutAssistant } from '../components/LoadoutAssistant';
import { ScheduledSwitches } from '../components/ScheduledSwitches';
import { useLoadouts } from '../hooks/useLoadouts';
import { PageHeader } from '../components/PageHeader';
import './Loadout.css';

export function Loadout() {
  const { profiles, error, unreachable, refresh } = useLoadouts();

  return (
    <div className="loadout-page">
      <PageHeader title="Loadout" hidden />
      <NVLinkTopology />
      <SwitchingBanner />
      <LoadoutError />
      <LoadoutAssistant onChanged={refresh} />
      <ProfileGrid profiles={profiles} loading={profiles === null && !error} error={error}
                   unreachable={unreachable} onRetry={refresh} onChanged={refresh} />
      {/* A list that could not be refreshed says nothing about which loadouts exist. */}
      <ScheduledSwitches loadouts={error ? null : profiles} />
    </div>
  );
}
