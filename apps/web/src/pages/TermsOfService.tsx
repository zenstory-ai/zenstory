import { LegalDocumentPage, type LegalSectionConfig } from '../components/LegalDocumentPage';

const TERMS_SECTIONS: LegalSectionConfig[] = [
  { key: 'acceptance' },
  { key: 'description' },
  { key: 'userResponsibilities', itemsKey: 'items', bullet: 'check' },
  { key: 'intellectualProperty' },
  { key: 'aiGeneratedContent', boxedContent: true },
  { key: 'subscriptionBilling' },
  { key: 'autoRenewalCancellation' },
  { key: 'refundPolicy' },
  { key: 'trialAndUpgrade' },
  { key: 'pricingChangesTaxes' },
  { key: 'termination' },
  { key: 'disclaimer' },
  { key: 'limitation' },
  { key: 'indemnification' },
  { key: 'governingLaw' },
  { key: 'changes' },
  { key: 'contact' },
];

export default function TermsOfService() {
  return (
    <LegalDocumentPage
      titleKey="terms.title"
      lastUpdatedKey="terms.lastUpdated"
      sectionsPrefix="terms.sections"
      sections={TERMS_SECTIONS}
    />
  );
}
