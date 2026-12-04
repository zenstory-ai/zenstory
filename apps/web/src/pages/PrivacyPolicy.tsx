import { LegalDocumentPage, type LegalSectionConfig } from '../components/LegalDocumentPage';

const PRIVACY_SECTIONS: LegalSectionConfig[] = [
  { key: 'introduction' },
  {
    key: 'dataCollection',
    cardSubsections: ['personalInfo', 'content', 'usage', 'technical'],
  },
  { key: 'dataUsage', itemsKey: 'items', bullet: 'check' },
  {
    key: 'dataSharing',
    plainSubsections: ['serviceProviders', 'analytics', 'aiTraining', 'legal', 'businessTransfer', 'userConsent'],
  },
  { key: 'dataSecurity', numberedMeasuresKey: 'measures' },
  { key: 'dataRetention' },
  { key: 'userRights', itemsKey: 'rights', bullet: 'check', noteKey: 'note', extraCardKey: 'dataExport' },
  { key: 'internationalTransfers' },
  { key: 'children' },
  { key: 'policyChanges' },
  { key: 'contact', emailKey: 'email' },
];

export default function PrivacyPolicy() {
  return (
    <LegalDocumentPage
      titleKey="title"
      lastUpdatedKey="lastUpdated"
      sectionsPrefix="sections"
      sections={PRIVACY_SECTIONS}
    />
  );
}
