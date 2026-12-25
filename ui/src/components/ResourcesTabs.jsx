import './ResourcesTabs.css';

const TABS = ['models', 'datasets', 'checkpoints', 'vectors', 'storage'];

// The page owns the URL (?tab=); this only reports the click.
export function ResourcesTabs({ activeTab, onChange }) {
  const handleTabClick = (tab) => {
    onChange?.(tab);
  };

  return (
    <div className="resources-tabs">
      {TABS.map((tab) => (
        <button
          key={tab}
          className={`resources-tab ${activeTab === tab ? 'active' : ''}`}
          onClick={() => handleTabClick(tab)}
        >
          {tab.charAt(0).toUpperCase() + tab.slice(1)}
        </button>
      ))}
    </div>
  );
}
