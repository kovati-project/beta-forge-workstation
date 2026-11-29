import { NVLinkTopology } from '../components/NVLinkTopology';
import { SwitchingBanner } from '../components/SwitchingBanner';
import { WhisperNotice } from '../components/WhisperNotice';
import { ProfileGrid } from '../components/ProfileGrid';
import { LoadoutAssistant } from '../components/LoadoutAssistant';
import { useLoadouts } from '../hooks/useLoadouts';
import './Loadout.css';

export function Loadout() {
  const { profiles, error, refresh } = useLoadouts();

  return (
    <div className="loadout-page">
      <NVLinkTopology />
      <SwitchingBanner />
      <WhisperNotice />
      <LoadoutAssistant onChanged={refresh} />
      <ProfileGrid profiles={profiles} loading={profiles === null && !error} error={error}
                   onChanged={refresh} />
    </div>
  );
}
